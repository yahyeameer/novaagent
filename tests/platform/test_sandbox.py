"""The optional AWS sandbox: it changes nothing until asked for, and it is one tenant's only.

``FakeAws`` stands in for AWS and runs the real shell scripts in a scratch directory, so what
is tested is the installed plugin driving the runtime's own shell. Its request and response
shapes are checked against the published AWS service model further down.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path

import pytest
import yaml

from nova.deploy.aws import render_tfvars
from nova.errors import RuntimeAdapterError, SpecError
from nova.runtime.hermes import HermesRuntime
from nova.runtime.hermes import materialize as _materialize
from nova.spec import load_bundle
from nova.spec.deployment import DeploymentSpec
from nova.spec.sandbox import SandboxSpec, interpreter_name, owned_by

from tests.waiting import wait_until

from .conftest import EXAMPLE_BUNDLE

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "deploy" / "aws"

ACME = "nova_acme-a1b2c3d4e5"
OTHER = "nova_globex-a1b2c3d4e5"


def deployment(**sandbox) -> DeploymentSpec:
    block = {"provider": "aws-agentcore", "region": "eu-west-1", "code_interpreter_id": ACME}
    return DeploymentSpec.parse({"sandbox": {**block, **sandbox}})


# ---------------------------------------------------------------------------
# Off by default
# ---------------------------------------------------------------------------


def test_without_a_sandbox_nothing_nova_writes_mentions_one(bundle, home, audit):
    runtime = HermesRuntime(home=home, tenant_id="acme")
    spec = bundle.agents[0]
    runtime.materialize_agent(spec, audit=audit, correlation_id="c", deployment=bundle.deployment)
    profile = runtime.paths.profile_dir(spec.id)
    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    assert "terminal" not in config
    assert "nova-sandbox" not in config["plugins"].get("enabled", [])
    assert not (profile / "nova-sandbox.json").exists()
    assert not (profile / "plugins" / "nova-sandbox").exists()
    assert "sandbox" not in bundle.deployment.to_dict()


def test_without_a_sandbox_the_infrastructure_render_is_unchanged():
    payload = render_tfvars(
        tenant_id="acme", infrastructure=DeploymentSpec().infrastructure, integrations=(),
        sandbox=DeploymentSpec().sandbox.to_tfvars(),
    )
    assert payload == {"tenant_id": "acme", "integrations": []}


# ---------------------------------------------------------------------------
# Whose sandbox it is
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tenant, foreign", [
    ("acme", OTHER),
    ("acme", "aws.codeinterpreter.v1"),          # shared by the whole AWS account
    ("acme", "nova_acme_labs-a1b2c3d4e5"),       # a tenant whose name starts the same way
    ("acme-labs", ACME),
    ("acme", "nova_acme"),
    ("acme", ACME + "\n"),
    ("acme", f"arn:aws:bedrock-agentcore:eu-west-1:1:code-interpreter-custom/{ACME}"),
])
def test_a_sandbox_that_is_not_the_tenants_own_is_refused(tenant, foreign):
    assert not owned_by(foreign, tenant)
    with pytest.raises(SpecError, match="own sandbox"):
        SandboxSpec(provider="aws-agentcore", code_interpreter_id=foreign).check_tenant(tenant)


def test_no_two_tenants_share_a_sandbox_name():
    """Tenant ids hold no underscore, so swapping hyphens for one cannot make two names meet."""
    tenants = ["acme", "acme-labs", "acmelabs", "a-cme-labs", "ac-me"]
    assert len({interpreter_name(t) for t in tenants}) == len(tenants)


def test_loading_a_bundle_refuses_another_tenants_sandbox(tmp_path):
    root = tmp_path / "bundle"
    shutil.copytree(EXAMPLE_BUNDLE, root)
    path = root / "deployment.yaml"
    path.write_text(path.read_text(encoding="utf-8") + (
        f"\nsandbox:\n  provider: aws-agentcore\n  code_interpreter_id: {OTHER}\n"), encoding="utf-8")
    with pytest.raises(SpecError, match="own sandbox"):
        load_bundle(root)
    path.write_text(path.read_text(encoding="utf-8").replace(OTHER, ACME), encoding="utf-8")
    # The region follows the infrastructure block when the sandbox does not name one.
    assert load_bundle(root).deployment.sandbox.region == "eu-west-2"


def test_materializing_checks_the_tenant_again(bundle, home, audit):
    runtime = HermesRuntime(home=home, tenant_id="acme")
    with pytest.raises(SpecError, match="own sandbox"):
        runtime.materialize_agent(bundle.agents[0], audit=audit, correlation_id="c",
                                  deployment=deployment(code_interpreter_id=OTHER))
    with pytest.raises(RuntimeAdapterError, match="tenant"):
        _materialize.build_sandbox_config(bundle.agents[0], deployment().sandbox, tenant_id="")
    assert not runtime.paths.profile_dir(bundle.agents[0].id).exists()


@pytest.mark.parametrize("change, message", [
    ({"provider": "docker"}, "not a sandbox"),
    ({"region": "moon"}, "not an AWS region"),
    ({"session_seconds": 90000}, "at most"),
    ({"surprise": 1}, "surprise"),
])
def test_a_sandbox_block_that_cannot_work_is_refused(change, message):
    with pytest.raises(SpecError, match=message):
        deployment(**change)


@pytest.mark.parametrize("key", ["backend", "env_type"])
def test_the_passthrough_cannot_send_commands_back_to_the_host(key):
    with pytest.raises(SpecError, match="sandbox is declared"):
        DeploymentSpec.parse({
            "sandbox": {"provider": "aws-agentcore", "region": "eu-west-1"},
            "runtime_config": {"terminal": {key: "local"}},
        })


# ---------------------------------------------------------------------------
# The installed plugin
# ---------------------------------------------------------------------------


class AwsError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}")
        self.response = {"Error": {"Code": code}}


class FakeAws:
    """AWS, as far as one interpreter is concerned. Each session has its own directory."""

    def __init__(self, root: Path) -> None:
        self.root, self.sessions, self.tasks = root, {}, {}
        self.calls: list[tuple[str, dict]] = []
        self.answer_as = ""
        self.vacated: list[Path] = []
        self.fail_next: list[Exception] = []
        self._lock = threading.Lock()

    def start_code_interpreter_session(self, **request):
        self.calls.append(("start", request))
        session = uuid.uuid4().hex
        home = self.vacated.pop() if self.vacated else self.root / session
        home.mkdir(parents=True)
        self.sessions[session] = home
        return {"sessionId": session, "codeInterpreterIdentifier":
                self.answer_as or request["codeInterpreterIdentifier"]}

    def stop_code_interpreter_session(self, **request):
        self.calls.append(("stop", request))
        self.sessions.pop(request["sessionId"], None)

    def expire_all(self):
        """End every session. The next one starts empty in the same place, as in AWS."""
        for home in self.sessions.values():
            shutil.rmtree(home)
            self.vacated.append(home)
        self.sessions.clear()

    def invoke_code_interpreter(self, **request):
        with self._lock:
            self.calls.append((request["name"], request))
        if self.fail_next and request["name"] == "startCommandExecution":
            raise self.fail_next.pop(0)
        home = self.sessions.get(request["sessionId"])
        if home is None:
            raise AwsError("ResourceNotFoundException", "session not found")
        return {"stream": [{"result": {"content": [], **getattr(self, request["name"])(
            home, **request["arguments"])}}]}

    def executeCommand(self, home, command):
        done = subprocess.run(["sh", "-c", command], cwd=home, capture_output=True, text=True, check=False,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(home)})
        return {"structuredContent": {"stdout": done.stdout, "stderr": done.stderr,
                                      "exitCode": done.returncode}}

    def startCommandExecution(self, home, command):
        task = uuid.uuid4().hex
        self.tasks[task] = subprocess.Popen(
            ["sh", "-c", command], cwd=home, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": str(home)})
        return {"structuredContent": {"taskId": task, "taskStatus": "submitted"}}

    def getTask(self, home, taskId):
        ended = self.tasks[taskId].poll() is not None
        return {"structuredContent": {"taskId": taskId,
                                      "taskStatus": "completed" if ended else "working"}}

    def stopTask(self, home, taskId):
        self.tasks[taskId].kill()
        return {"structuredContent": {"taskId": taskId, "taskStatus": "canceled"}}

    def writeFiles(self, home, content):
        for item in content:
            assert not item["path"].startswith("/"), "AWS refuses absolute upload paths"
            (home / item["path"]).write_bytes(item["blob"])
        return {}


def install(home: Path, audit, *, tenant: str = "acme", interpreter: str = ACME, agent: int = 0,
            **sandbox) -> Path:
    runtime = HermesRuntime(home=home, tenant_id=tenant)
    spec = load_bundle(EXAMPLE_BUNDLE).agents[agent]
    runtime.materialize_agent(
        spec, audit=audit, correlation_id="c",
        deployment=deployment(code_interpreter_id=interpreter, **sandbox))
    return runtime.paths.profile_dir(spec.id)


def load_plugin(profile: Path):
    """The installed copy, the way the runtime finds it."""
    entry = profile / "plugins" / "nova-sandbox" / "__init__.py"
    spec = importlib.util.spec_from_file_location(f"nova_sandbox_{uuid.uuid4().hex}", entry)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def aws(tmp_path):
    return FakeAws(tmp_path / "aws")


@pytest.fixture
def plugin(home, audit, aws, monkeypatch):
    profile = install(home, audit)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    module = load_plugin(profile)
    monkeypatch.setattr(module, "_client", lambda region: aws)
    return module


@pytest.fixture
def shell(plugin):
    env = plugin.build_provider().create_environment(cwd="~", timeout=30)
    yield env
    env.cleanup()


def test_an_agent_with_a_sandbox_is_configured_to_use_only_it(home, audit):
    profile = install(home, audit)
    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    assert config["terminal"] == {"backend": "nova_agentcore"}
    assert "nova-sandbox" in config["plugins"]["enabled"]
    grant = json.loads((profile / "nova-sandbox.json").read_text(encoding="utf-8"))
    assert (grant["tenant_id"], grant["code_interpreter_id"]) == ("acme", ACME)


def test_the_plugin_imports_nothing_from_nova():
    assert not re.search(r"^\s*(from|import) nova\b",
                         _materialize.SANDBOX_ENTRY.read_text(encoding="utf-8"), re.MULTILINE)


def test_the_plugin_registers_the_backend_the_config_names(plugin):
    seen = []
    plugin.register(type("Ctx", (), {
        "register_terminal_environment_provider": lambda self, p: seen.append(p)})())
    assert [p.name for p in seen] == [_materialize.SANDBOX_BACKEND]
    assert seen[0].skip_container_guards is False, "approvals must stay as they were"
    assert seen[0].serves_hosted_scopes is False


def test_commands_keep_their_state_input_and_exit_code(shell):
    assert shell.execute("mkdir work && cd work && export COLOR=blue")["returncode"] == 0
    reply = shell.execute('read -r line; echo "$line $COLOR $(basename "$PWD")"; exit 7',
                          stdin_data="hello\n")
    assert (reply["output"].strip(), reply["returncode"]) == ("hello blue work", 7)


def test_large_input_and_output_arrive_whole(shell):
    body = "naïve 'quoted' $HOME\n" * 20_000
    assert shell.execute("cat > big.txt", stdin_data=body)["returncode"] == 0
    assert shell.execute("cat big.txt")["output"].strip() == body.strip()


def test_two_commands_can_run_at_once(shell):
    """Code execution talks to the sandbox while the program it started is still running."""
    results = {}
    slow = threading.Thread(target=lambda: results.update(slow=shell.execute(
        "for i in $(seq 100); do [ -f go ] && break; sleep 0.1; done; cat go")))
    slow.start()
    shell.execute("echo released > go")
    slow.join(20)
    assert results["slow"]["output"].strip() == "released"


def test_a_command_that_runs_too_long_is_killed_inside_the_sandbox(shell, aws):
    reply = shell.execute("echo $BASHPID > pid; sleep 300; echo never", timeout=1)
    assert reply["returncode"] == 124
    pid = int(next(aws.root.rglob("pid")).read_text(encoding="utf-8"))
    wait_until(lambda: not alive(pid), timeout=15)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_nothing_from_the_host_environment_is_sent(home, audit, aws, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "host-secret-value")
    monkeypatch.setenv("ACME_LLM_KEY", "model-secret-value")
    profile = install(home, audit)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    module = load_plugin(profile)
    monkeypatch.setattr(module, "_client", lambda region: aws)
    env = module.build_provider().create_environment(cwd="~", timeout=30)
    try:
        output = env.execute("env")["output"]
    finally:
        env.cleanup()
    for text in (output, repr(aws.calls)):
        assert "host-secret-value" not in text and "model-secret-value" not in text


def test_every_environment_gets_its_own_session_and_ends_it(plugin, aws):
    provider = plugin.build_provider()
    first, second = (provider.create_environment(cwd="~", timeout=30) for _ in range(2))
    first.execute("echo private > note")
    assert second.execute("cat note")["returncode"] != 0
    first.cleanup()
    second.cleanup()
    assert aws.sessions == {}
    assert {r["codeInterpreterIdentifier"] for _, r in aws.calls} == {ACME}


def test_a_session_aws_ended_is_replaced_and_the_agent_is_told(shell, aws):
    shell.execute("echo x > note")
    aws.expire_all()
    reply = shell.execute("cat note 2>/dev/null || echo empty")
    assert reply["output"].strip() == "empty"
    assert reply.get("environment_recreated")


# -- refusals ---------------------------------------------------------------


def tamper(profile: Path, **changes) -> None:
    path = profile / "nova-sandbox.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **changes}), encoding="utf-8")


@pytest.mark.parametrize("changes", [
    {"code_interpreter_id": OTHER},
    {"code_interpreter_id": "aws.codeinterpreter.v1"},
    {"code_interpreter_id": ""},
    {"tenant_id": "globex", "code_interpreter_id": OTHER},   # a whole grant copied across
    {"agent_id": "somebody-else"},
    {"region": ""},
])
def test_a_grant_that_is_not_this_agents_is_refused_before_aws_is_called(plugin, aws, home, changes):
    tamper(plugin._profile_dir(), **changes)
    provider = plugin.build_provider()
    assert provider.is_available() is False
    with pytest.raises(plugin.SandboxRefused):
        provider.create_environment(cwd="~", timeout=30)
    assert aws.calls == []


def test_one_agent_cannot_enter_through_anothers_plugin(plugin, home, audit, aws, monkeypatch):
    other = install(home, audit, agent=1)
    monkeypatch.setenv("HERMES_HOME", str(other))
    with pytest.raises(plugin.SandboxRefused, match="different agent"):
        plugin.build_provider().create_environment(cwd="~", timeout=30)
    assert aws.calls == []


def test_an_answer_from_the_wrong_sandbox_is_stopped_and_refused(plugin, aws):
    aws.answer_as = OTHER
    with pytest.raises(plugin.SandboxRefused):
        plugin.build_provider().create_environment(cwd="~", timeout=30)
    assert [name for name, _ in aws.calls] == ["start", "stop"]


def test_a_command_aws_may_have_run_is_not_sent_twice(shell, aws):
    from terminal_backends.environment import EnvironmentConnectionError

    aws.calls.clear()
    aws.fail_next = [TimeoutError("read timed out")]
    with pytest.raises(EnvironmentConnectionError):
        shell.execute("echo charged >> ledger")
    assert [name for name, _ in aws.calls].count("startCommandExecution") == 1
    aws.fail_next = [AwsError("ThrottlingException")]
    assert shell.execute("echo fine")["output"].strip() == "fine"


def test_an_agent_without_its_own_aws_keys_never_borrows_the_hosts(home, audit, monkeypatch):
    """One process serving several agents, this one with only a Bedrock API key."""
    import agent.bedrock_adapter as bedrock
    import agent.secret_scope as scope
    import hermes_constants

    module = load_plugin(install(home, audit))
    monkeypatch.setattr(bedrock, "_require_boto3", lambda: pytest.importorskip("boto3"))
    monkeypatch.setattr(bedrock, "scoped_aws_session_kwargs", dict)
    monkeypatch.setattr(scope, "is_multiplex_active", lambda: True)
    monkeypatch.setattr(hermes_constants, "get_hermes_home_override", lambda: "/profile")
    with pytest.raises(module.SandboxRefused, match="credentials of its own"):
        module._client("eu-west-1")


# -- through the runtime ----------------------------------------------------


def test_the_runtime_never_falls_back_to_the_host(home, audit, monkeypatch):
    """The plugin did not load. The configured backend is unknown, and that is an error."""
    from terminal_backends.backends import _create_environment

    monkeypatch.setenv("HERMES_HOME", str(install(home, audit)))
    with pytest.raises(ValueError, match="Unknown environment type"):
        _create_environment(_materialize.SANDBOX_BACKEND, "", "~", 30)


def test_a_stray_environment_file_cannot_move_commands_to_the_host(home, audit, monkeypatch):
    from hermes_cli.terminal_env import resolve_terminal_env

    profile = install(home, audit)
    config = yaml.safe_load((profile / "config.yaml").read_text(encoding="utf-8"))
    resolved = resolve_terminal_env(base_env={"TERMINAL_ENV": "local"}, raw_terminal=config["terminal"])
    assert resolved.values["TERMINAL_ENV"] == "nova_agentcore"


def test_every_request_matches_the_aws_service_model(shell, aws):
    """What the plugin really sent, checked by the AWS client's own rules. No network."""
    boto3 = pytest.importorskip("boto3")
    from botocore.validate import ParamValidator

    shell.execute("cat > big", stdin_data="x" * 100_000)
    shell.execute("sleep 5", timeout=1)
    shell.cleanup()
    service = boto3.client("bedrock-agentcore", region_name="eu-west-1", aws_access_key_id="x",
                           aws_secret_access_key="x").meta.service_model
    operations = {"start": "StartCodeInterpreterSession", "stop": "StopCodeInterpreterSession"}
    invoke = service.operation_model("InvokeCodeInterpreter").input_shape
    sent = {name for name, _ in aws.calls}
    assert {"start", "executeCommand", "startCommandExecution", "getTask", "writeFiles", "stop"} <= sent
    assert sent - set(operations) <= set(invoke.members["name"].enum)
    for name, request in aws.calls:
        shape = service.operation_model(operations.get(name, "InvokeCodeInterpreter")).input_shape
        report = ParamValidator().validate(request, shape)
        assert not report.has_errors(), f"{name}: {report.generate_report()}"


def test_an_error_inside_the_answer_is_an_error(plugin):
    """AWS can accept a request and report the failure in the stream."""
    with pytest.raises(RuntimeError) as caught:
        plugin.AgentCoreSession._read(
            {"stream": [{"throttlingException": {"message": "slow down"}}]})
    assert plugin._is_throttle(plugin._error_code(caught.value))


# ---------------------------------------------------------------------------
# Deployment
# ---------------------------------------------------------------------------


def test_doctor_says_so_until_the_sandbox_exists(bundle, runtime):
    row = runtime.deployment_readiness(bundle.agents[0], deployment(code_interpreter_id=""))
    assert any("cannot run commands yet" in w for w in row["warnings"])
    row = runtime.deployment_readiness(bundle.agents[0], deployment())
    assert not any("cannot run commands" in w for w in row["warnings"])


def test_the_render_asks_for_a_sandbox_without_internet_by_default():
    assert deployment().sandbox.to_tfvars() == {
        "code_sandbox_enabled": True, "code_sandbox_internet": False}


def test_terraform_names_the_sandbox_the_way_nova_checks_it():
    text = (MODULE / "sandbox.tf").read_text(encoding="utf-8")
    assert '"nova_${replace(var.tenant_id, "-", "_")}"' in text
    assert "ExecutionRoleArn" not in text, "code in the sandbox must hold no AWS identity"


def test_the_runtime_may_use_its_own_sandbox_and_manage_none():
    sandbox = (MODULE / "sandbox.tf").read_text(encoding="utf-8")
    assert set(re.findall(r'"(bedrock-agentcore:\w+)"', sandbox)) == {
        "bedrock-agentcore:InvokeCodeInterpreter",
        "bedrock-agentcore:StartCodeInterpreterSession",
        "bedrock-agentcore:StopCodeInterpreterSession",
    }
    iam = (MODULE / "iam.tf").read_text(encoding="utf-8")
    assert iam.count("actions   = local.code_sandbox_actions") == 2
    assert iam.count("resources = local.code_sandbox_arns") == 2
    assert "bedrock-agentcore" not in iam, "grants must go through the tenant-scoped locals"
