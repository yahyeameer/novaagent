"""The tenant's AWS sandbox, as installed into the runtime.

Copied verbatim into each agent's profile, so it imports nothing from NOVA. It registers one
terminal backend, which the runtime uses for shell commands, code execution and file tools.
Each session is a separate AWS microVM that is wiped when it ends.

What keeps tenants apart, in the order it is checked:

* The grant beside the profile must match the profile's own ownership marker, and the
  runtime must be running *as* that profile.
* The interpreter id must carry this tenant's name. The account-wide AWS interpreter and
  another tenant's are refused before any call is made.
* AWS credentials come from this agent's own profile whenever the runtime serves several.
* The session id lives in this object only. Sessions are never listed, named by a caller,
  saved or resumed, so there is nothing to attach to by mistake.
* No environment variable or credential is sent into the sandbox by this plugin.

Every failure raises. There is no path from here to running a command on the host.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shlex
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

BACKEND_NAME = "nova_agentcore"
CONFIG_FILENAME = "nova-sandbox.json"
MARKER_FILENAME = "nova-agent.json"

#: Larger scripts and input are uploaded as files instead of sitting on a command line.
INLINE_LIMIT = 48_000
#: Output beyond this keeps its start and its end.
OUTPUT_LIMIT = 16 * 1024 * 1024
#: Replace a session this long before AWS ends it, so a command is not started into a
#: sandbox that is about to disappear.
EXPIRY_MARGIN_SECONDS = 30
FINISHED = frozenset({"completed", "canceled", "cancelled", "failed"})

_REPLY = re.compile(r"NOVA-REPLY ([A-Za-z0-9+/=]*) (\d+) END")
_GONE = re.compile(r"session.*(not found|expired|terminated|stopped|not active|does not exist)", re.IGNORECASE | re.DOTALL)


class SandboxRefused(RuntimeError):
    """This agent may not use the sandbox it was pointed at."""


class AwsStreamError(RuntimeError):
    """A failure AWS reported inside an answer it had already begun."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        #: The shape botocore gives its own errors, so both kinds are read one way.
        self.response = {"Error": {"Code": code, "Message": message}}


class SessionGone(RuntimeError):
    """AWS ended the session."""


def _unreachable(reason: str) -> Exception:
    """The runtime's own "backend is down" error, which it reports without a fallback."""
    from terminal_backends.environment import EnvironmentConnectionError

    return EnvironmentConnectionError(reason)


# ---------------------------------------------------------------------------
# The grant
# ---------------------------------------------------------------------------


def _profile_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SandboxRefused(f"{path.name} is missing or unreadable; run `nova apply`") from exc
    if not isinstance(data, dict):
        raise SandboxRefused(f"{path.name} is not valid; run `nova apply`")
    return data


def load_grant(profile: Path) -> dict[str, Any]:
    """This agent's sandbox, or :class:`SandboxRefused`."""
    grant = _read_json(profile / CONFIG_FILENAME)
    marker = _read_json(profile / MARKER_FILENAME)
    tenant, agent = str(grant.get("tenant_id") or ""), str(grant.get("agent_id") or "")
    if not tenant or not agent:
        raise SandboxRefused("the sandbox grant names no tenant or agent; run `nova apply`")
    if (marker.get("tenant_id"), marker.get("agent_id")) != (tenant, agent):
        raise SandboxRefused("the sandbox grant was written for a different tenant or agent")
    interpreter = str(grant.get("code_interpreter_id") or "")
    if not interpreter:
        raise SandboxRefused(
            "this tenant's sandbox has not been created yet. Create it, put its id in "
            "deployment.yaml as sandbox.code_interpreter_id, and run `nova apply`"
        )
    owned = re.escape("nova_" + tenant.replace("-", "_")) + r"-[A-Za-z0-9]{10}"
    if not re.fullmatch(owned, interpreter):
        raise SandboxRefused(f"sandbox {interpreter!r} does not belong to tenant {tenant!r}")
    if not grant.get("region"):
        raise SandboxRefused("the sandbox grant names no region; run `nova apply`")
    return grant


def _check_running_as(profile: Path) -> None:
    """The runtime can serve several agents in one process; only this profile's may enter."""
    from hermes_constants import get_hermes_home

    if Path(get_hermes_home()).resolve() != profile.resolve():
        raise SandboxRefused("this sandbox belongs to a different agent's profile")


def _client(region: str) -> Any:
    """An AWS client signed as this agent, never as whichever profile started the process."""
    from agent.bedrock_adapter import _require_boto3, scoped_aws_session_kwargs
    from agent.secret_scope import is_multiplex_active
    from hermes_constants import get_hermes_home_override

    boto3 = _require_boto3()
    from botocore.config import Config

    kwargs = scoped_aws_session_kwargs()
    if not kwargs and get_hermes_home_override() is not None and is_multiplex_active():
        # A Bedrock API key satisfies the model provider but cannot sign these calls, and
        # boto3 would quietly use the host's identity instead.
        raise SandboxRefused(
            "this agent has no AWS credentials of its own for the sandbox. Set "
            "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, or AWS_PROFILE, in its .env"
        )
    return boto3.session.Session(**kwargs).client(
        "bedrock-agentcore",
        region_name=region,
        # No automatic retries: repeating a request that timed out could run a command twice.
        # ``_invoke`` retries what is known to be safe.
        config=Config(connect_timeout=10, read_timeout=120, max_pool_connections=20,
                      retries={"total_max_attempts": 1}),
    )


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    return str(((response or {}).get("Error") or {}).get("Code") or "") if isinstance(response, dict) else ""


def _is_throttle(code: str) -> bool:
    return "throttl" in code.lower() or "toomanyrequests" in code.lower()


# ---------------------------------------------------------------------------
# One session
# ---------------------------------------------------------------------------


class RunningCommand:
    """One command in the sandbox, shaped like a local process."""

    def __init__(self, wait: Callable[[], tuple[bytes, int]], stop: Callable[[], None]) -> None:
        read_fd, self._write_fd = os.pipe()
        self.stdout = os.fdopen(read_fd, "r", encoding="utf-8", errors="replace")
        self.returncode: Optional[int] = None
        self._wait, self._stop = wait, stop
        self._done = threading.Event()
        threading.Thread(target=self._run, name="nova-sandbox", daemon=True).start()

    def _run(self) -> None:
        try:
            output, code = self._wait()
        except Exception as exc:
            logger.warning("lost a sandbox command: %s", exc, exc_info=True)
            output, code = f"[the sandbox stopped responding: {exc}]\n".encode(), 1
        try:
            with os.fdopen(self._write_fd, "wb") as pipe:
                pipe.write(output)
        except OSError:
            pass  # The reader has gone; there is nobody left to tell.
        # Last, so that a command is never seen as finished while its output is on the way.
        self.returncode = code
        self._done.set()

    def poll(self) -> Optional[int]:
        return self.returncode if self._done.is_set() else None

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        self._done.wait(timeout)
        return self.poll()

    def kill(self) -> None:
        if not self._done.is_set():
            threading.Thread(target=self._stop, name="nova-sandbox-stop", daemon=True).start()


class AgentCoreSession:
    """One agent's private Code Interpreter session."""

    def __init__(self, client: Any, grant: dict[str, Any]) -> None:
        self._client = client
        self._interpreter = str(grant["code_interpreter_id"])
        self._label = re.sub(
            r"[^A-Za-z0-9-]", "-", f"nova-{grant['tenant_id']}-{grant['agent_id']}")[:100]
        self._lifetime = int(grant.get("session_seconds") or 3600)
        self._lock = threading.RLock()
        self._session = ""
        self._expires = 0.0
        self._closed = False
        self._collected: list[str] = []
        # no-tmp: ok — a directory inside the sandbox, not on this host
        self.scratch = f"/tmp/nova-{uuid.uuid4().hex[:12]}"
        self.home = ""
        #: Set once the shell exists, so a replaced session can be prepared again.
        self.shell: Any = None

    # -- session ----------------------------------------------------------

    def connect(self) -> None:
        """Start a fresh session. Never resumes one."""
        with self._lock:
            if self._closed:
                raise _unreachable("this sandbox session was closed")
            try:
                reply = self._client.start_code_interpreter_session(
                    codeInterpreterIdentifier=self._interpreter,
                    name=self._label,
                    sessionTimeoutSeconds=self._lifetime,
                )
            except Exception as exc:
                raise _unreachable(f"could not start the tenant's AWS sandbox: {exc}") from exc
            self._session = str(reply["sessionId"])
            self._expires = time.monotonic() + self._lifetime
            self._collected.clear()
            served = str(reply.get("codeInterpreterIdentifier") or "")
            if served.rsplit("/", 1)[-1] != self._interpreter:
                self._stop_session()
                raise SandboxRefused(f"AWS answered with sandbox {served!r}, which is not ours")
            try:
                self.home = self._capture(
                    f"umask 077 && mkdir -p {self.scratch} && pwd").strip().splitlines()[-1]
            except Exception as exc:
                self._stop_session()
                raise _unreachable(f"the AWS sandbox did not start properly: {exc}") from exc

    def _reconnect(self) -> None:
        """Replace a session AWS ended. Its files are gone, and the runtime is told so."""
        self._session = ""
        self.connect()
        if self.shell is not None:
            self.shell.cwd = self.home
            self.shell.init_session()
            self.shell._mark_recreated()

    def _stop_session(self) -> None:
        session, self._session = self._session, ""
        if not session:
            return
        try:
            self._client.stop_code_interpreter_session(
                codeInterpreterIdentifier=self._interpreter, sessionId=session)
        except Exception as exc:
            if "ResourceNotFound" not in _error_code(exc) and not _GONE.search(str(exc)):
                self._session = session
                raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_session()

    # -- calls ------------------------------------------------------------

    def _invoke(self, name: str, arguments: dict[str, Any], *, repeatable: bool = True) -> dict[str, Any]:
        """One tool call. ``repeatable`` is false for the call that starts a command."""
        session = self._session
        if not session:
            raise SessionGone("the sandbox session has ended")
        for attempt in range(5):
            try:
                return self._read(self._client.invoke_code_interpreter(
                    codeInterpreterIdentifier=self._interpreter, sessionId=session,
                    name=name, arguments=arguments))
            except Exception as exc:
                code = _error_code(exc)
                if "ResourceNotFound" in code or _GONE.search(str(exc)):
                    raise SessionGone(str(exc)) from exc
                # A throttled request was turned away, so it is safe to send again. Anything
                # else might have run.
                refused = "AccessDenied" in code or "Validation" in code
                if attempt == 4 or refused or not (repeatable or _is_throttle(code)):
                    raise
                time.sleep(0.25 * 2 ** attempt)
        raise AssertionError("unreachable")

    @staticmethod
    def _read(reply: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for event in reply["stream"]:
            if "result" in event:
                part = event["result"]
                result["text"] = result.get("text", "") + "".join(
                    str(block.get("text") or "") for block in part.get("content") or [])
                result["isError"] = result.get("isError") or part.get("isError")
                result.update({k: v for k, v in (part.get("structuredContent") or {}).items()
                               if v is not None})
            else:
                kind, detail = next(iter(event.items()))
                raise AwsStreamError(
                    kind[:1].upper() + kind[1:], str((detail or {}).get("message") or ""))
        return result

    def _capture(self, script: str) -> str:
        """Output of a short helper command."""
        reply = self._invoke("executeCommand", {"command": f"bash -c {shlex.quote(script)}"})
        if reply.get("isError") or reply.get("exitCode"):
            raise RuntimeError(str(reply.get("stderr") or reply.get("text") or "command failed")[:500])
        return str(reply.get("stdout") or reply.get("text") or "")

    # -- commands ---------------------------------------------------------

    def start(self, request: Any) -> RunningCommand:
        with self._lock:
            if self._closed:
                raise _unreachable("this sandbox session was closed")
            try:
                if not self._session or time.monotonic() > self._expires - EXPIRY_MARGIN_SECONDS:
                    raise SessionGone("the sandbox session has ended")
                folder, task = self._launch(request)
            except SessionGone:
                # The command was not started, so running it in the new session is not a repeat.
                self._stop_session()
                self._reconnect()
                try:
                    folder, task = self._launch(request)
                except Exception as exc:
                    raise _unreachable(f"the AWS sandbox is not usable: {exc}") from exc
            except Exception as exc:
                raise _unreachable(f"the AWS sandbox did not accept a command: {exc}") from exc
            session = self._session
        return RunningCommand(lambda: self._collect(session, folder, task),
                              lambda: self._interrupt(folder, task))

    def _launch(self, request: Any) -> tuple[str, str]:
        """Start a script as a background task that leaves its output and exit code on disk.

        Files, because they give the same answer however AWS reports a task's output, and
        they keep the bytes exact.
        """
        folder = f"{self.scratch}/{uuid.uuid4().hex}"
        steps = ["umask 077"]
        if self._collected:
            steps.append("rm -rf " + " ".join(self._collected))
        steps.append(f"mkdir {folder} || exit 1")
        steps.append(self._place(request.script, f"{folder}/script"))
        source = "/dev/null"
        if request.stdin is not None:
            source = f"{folder}/stdin"
            steps.append(self._place(request.stdin, source))
        shell = "bash -l" if request.login else "bash"
        steps += [
            # Job control gives the command its own process group, which is what gets killed.
            "set -m",
            f"{shell} {folder}/script <{source} >{folder}/out 2>&1 &",
            f"echo $! >{folder}/pid",
            "wait $!",
            f"echo $? >{folder}/code.tmp; mv {folder}/code.tmp {folder}/code",
        ]
        reply = self._invoke(
            "startCommandExecution", {"command": f"bash -c {shlex.quote(chr(10).join(steps))}"},
            repeatable=False)
        if reply.get("isError") or not reply.get("taskId"):
            raise RuntimeError(str(reply.get("text") or "AWS returned no task id")[:500])
        self._collected.clear()
        return folder, str(reply["taskId"])

    def _place(self, text: str, target: str) -> str:
        """A shell step that puts ``text`` at ``target``, uploading it first when it is large."""
        data = text.encode("utf-8", errors="surrogateescape")
        encoded = base64.b64encode(data).decode("ascii")
        if len(encoded) <= INLINE_LIMIT:
            return f"printf %s '{encoded}' | base64 -d >{target} || exit 1"
        # AWS takes upload paths relative to the sandbox's starting directory.
        name = f".nova-upload-{uuid.uuid4().hex}"
        reply = self._invoke("writeFiles", {"content": [{"path": name, "blob": data}]})
        if reply.get("isError"):
            raise RuntimeError(f"upload failed: {str(reply.get('text') or '')[:500]}")
        return f"mv {shlex.quote(f'{self.home}/{name}')} {target} || exit 1"

    def _collect(self, session: str, folder: str, task: str) -> tuple[bytes, int]:
        delay, missing = 0.1, 0
        while True:
            if self._session != session:
                raise SessionGone("the sandbox session ended while the command was running")
            status = str(self._invoke("getTask", {"taskId": task}).get("taskStatus") or "").lower()
            if status in FINISHED or not status:
                found = self._fetch(folder)
                if found is not None:
                    self._collected.append(folder)
                    return found
                missing += 1
                if missing >= 5:
                    raise RuntimeError(f"the command ended without a result ({status or 'no status'})")
            time.sleep(delay)
            delay = min(delay * 1.5, 2.0)

    def _fetch(self, folder: str) -> Optional[tuple[bytes, int]]:
        half = OUTPUT_LIMIT // 2
        text = self._capture(
            f"cd {folder} && [ -f code ] || exit 0\n"
            f"if [ $(wc -c <out) -gt {OUTPUT_LIMIT} ]; then\n"
            f"  body() {{ head -c {half} out; printf '\\n[output shortened]\\n'; tail -c {half} out; }}\n"
            "else body() { cat out; }; fi\n"
            "printf 'NOVA-REPLY '; body | base64 | tr -d '\\n'; printf ' %s END\\n' \"$(cat code)\"")
        if not text.strip():
            return None
        match = _REPLY.search(text)
        if match is None:
            raise RuntimeError("the command's output arrived incomplete")
        return base64.b64decode(match.group(1)), int(match.group(2))

    def _interrupt(self, folder: str, task: str) -> None:
        for name, call in (
            ("signal", lambda: self._capture(
                f"p=$(cat {folder}/pid) || exit 0; kill -TERM -- -$p; sleep 0.3; kill -KILL -- -$p; true")),
            ("stopTask", lambda: self._invoke("stopTask", {"taskId": task})),
        ):
            try:
                call()
            except Exception as exc:
                logger.debug("sandbox %s after an interrupt: %s", name, exc, exc_info=True)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _as_backend(client: Any, grant: dict[str, Any]) -> Any:
    """The session as the runtime's own backend type. The runtime is imported when it is
    needed and not before, so this file still loads and explains itself without one."""
    from agent.terminal_env_provider import ScriptBackend

    return type("AgentCoreBackend", (AgentCoreSession, ScriptBackend),
                {"__module__": __name__})(client, grant)


class SandboxProvider:
    """What the runtime needs to know about this backend, and how to open it."""

    name = BACKEND_NAME
    display_name = "NOVA AWS sandbox"
    is_remote = True
    is_container = True
    #: Its sessions are not addressed by the runtime's hosted tenant scope, so it must not
    #: claim to serve one. The runtime then refuses it there.
    serves_hosted_scopes = False

    @property
    def skip_container_guards(self) -> bool:
        """Keep every approval the agent had before. A sandbox is no reason to govern less."""
        return False

    @property
    def default_cwd(self) -> str:
        return "~"

    @property
    def env_description(self) -> str:
        return ("a private AWS sandbox (Linux). Its files are deleted when the session ends, so "
                "put results in your answer instead of leaving them on disk")

    def is_available(self) -> bool:
        try:
            load_grant(_profile_dir())
        except SandboxRefused as exc:
            logger.error("the NOVA sandbox cannot be used: %s", exc)
            return False
        return True

    def create_environment(self, *, cwd: str, timeout: int, task_id: str = "default",
                           image: Optional[str] = None,
                           container_config: Optional[dict[str, object]] = None,
                           **kwargs: object) -> Any:
        profile = _profile_dir()
        _check_running_as(profile)
        grant = load_grant(profile)
        backend = _as_backend(_client(str(grant["region"])), grant)
        backend.connect()
        try:
            start_in = cwd if cwd.startswith("/") else backend.home
            shell = backend.open(cwd=start_in, timeout=timeout, scratch=backend.scratch)
        except BaseException:
            backend.close()
            raise
        backend.shell = shell
        return shell


def build_provider() -> Any:
    from agent.terminal_env_provider import TerminalEnvironmentProvider

    return type("NovaSandboxProvider", (SandboxProvider, TerminalEnvironmentProvider),
                {"__module__": __name__})()


def register(ctx: Any) -> None:
    """Called once by the plugin loader. Registered even when the grant is bad, so that the
    agent is told what is wrong; using it still refuses."""
    ctx.register_terminal_environment_provider(build_provider())
