"""Where agents run code, when the tenant wants that to happen away from the host.

Absent, nothing changes: an agent's commands run wherever the runtime already runs them.
Declared, every agent in the bundle runs its commands in a sandbox that belongs to this
tenant alone. The one provider today is Amazon Bedrock AgentCore Code Interpreter. It needs
an AWS account and nothing else from AWS, so the agents themselves may run on any server.

**The sandbox belongs to one tenant, and its id proves it.** AWS builds an interpreter's id
from the name it was created with, and ``deploy/aws`` names it after the tenant. Another
tenant's interpreter, or the ``aws.codeinterpreter.v1`` one that a whole account shares, is
therefore refused by reading the id, before anything is sent to AWS. The installed plugin
repeats the check when it runs (``nova/runtime/hermes/sandbox_tool.py``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from nova._fields import Doc
from nova.errors import SpecError

AGENTCORE = "aws-agentcore"
PROVIDERS = (AGENTCORE,)

#: AWS caps an interpreter's name at 48 characters, and ``nova_`` takes five of them.
MAX_TENANT_LENGTH = 43

DEFAULT_SESSION_SECONDS = 3600
MIN_SESSION_SECONDS = 300
#: The longest session AWS allows.
MAX_SESSION_SECONDS = 28800

_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d$")


def interpreter_name(tenant_id: str) -> str:
    """The name ``deploy/aws`` creates this tenant's interpreter under.

    AWS allows no hyphens in the name. A tenant id allows no underscores, so two tenants can
    never map to one name.
    """
    return "nova_" + tenant_id.replace("-", "_")


def owned_by(interpreter_id: str, tenant_id: str) -> bool:
    """Whether this id is one AWS could only have issued for this tenant's interpreter."""
    pattern = re.escape(interpreter_name(tenant_id)) + r"-[A-Za-z0-9]{10}"
    return bool(tenant_id) and re.fullmatch(pattern, interpreter_id) is not None


@dataclass(frozen=True)
class SandboxSpec:
    """The ``sandbox:`` block of ``deployment.yaml``."""

    provider: str = ""
    region: str = ""
    #: Empty until Terraform has created it. Agents then refuse to run code rather than
    #: running it on the host.
    code_interpreter_id: str = ""
    session_seconds: int = DEFAULT_SESSION_SECONDS
    #: Whether code in the sandbox may reach the public internet. Rendered into Terraform.
    internet: bool = False
    source: Optional[Path] = None

    @property
    def declared(self) -> bool:
        return bool(self.provider)

    @classmethod
    def parse(cls, doc: Optional[Doc], *, default_region: str = "") -> SandboxSpec:
        if doc is None:
            return cls()
        provider = doc.str_("provider", required=True)
        if provider not in PROVIDERS:
            raise SpecError(
                f"{provider!r} is not a sandbox NOVA supports; use {', '.join(PROVIDERS)}, or "
                "remove the sandbox block to run commands where the agents run",
                field="sandbox.provider", source=doc.source,
            )
        region = doc.str_("region") or default_region
        if not _REGION.match(region):
            raise SpecError(
                f"{region!r} is not an AWS region. Name the one the sandbox was created in, "
                "such as eu-west-1",
                field="sandbox.region", source=doc.source,
            )
        seconds = doc.int_("session_seconds", default=DEFAULT_SESSION_SECONDS,
                           minimum=MIN_SESSION_SECONDS)
        if seconds is None or seconds > MAX_SESSION_SECONDS:
            raise SpecError(
                f"must be at most {MAX_SESSION_SECONDS}, the longest session AWS allows",
                field="sandbox.session_seconds", source=doc.source,
            )
        spec = cls(
            provider=provider,
            region=region,
            code_interpreter_id=doc.str_("code_interpreter_id"),
            session_seconds=seconds,
            internet=doc.bool_("internet"),
            source=doc.source,
        )
        doc.reject_unknown()
        return spec

    def check_tenant(self, tenant_id: str) -> None:
        """Refuse a sandbox that is not provably this tenant's own."""
        if not self.declared:
            return
        if len(tenant_id) > MAX_TENANT_LENGTH:
            raise SpecError(
                f"needs a tenant id of at most {MAX_TENANT_LENGTH} characters, because AWS "
                f"limits the name of a sandbox; {tenant_id!r} has {len(tenant_id)}",
                field="sandbox", source=self.source,
            )
        if self.code_interpreter_id and not owned_by(self.code_interpreter_id, tenant_id):
            raise SpecError(
                f"{self.code_interpreter_id!r} is not tenant {tenant_id!r}'s own sandbox. Its id "
                f"must be {interpreter_name(tenant_id)}-xxxxxxxxxx, which is what deploy/aws "
                "creates and prints as code_sandbox_id. A sandbox shared with another tenant "
                "would mix their data",
                field="sandbox.code_interpreter_id", source=self.source,
            )

    def to_dict(self) -> dict[str, Any]:
        if not self.declared:
            return {}
        out: dict[str, Any] = {
            "provider": self.provider, "region": self.region,
            "session_seconds": self.session_seconds, "internet": self.internet,
        }
        if self.code_interpreter_id:
            out["code_interpreter_id"] = self.code_interpreter_id
        return out

    def to_tfvars(self) -> dict[str, Any]:
        """Terraform input. Empty when undeclared, so existing renders do not change."""
        if not self.declared:
            return {}
        return {"code_sandbox_enabled": True, "code_sandbox_internet": self.internet}


def check_no_conflicting_backend(
    sandbox: SandboxSpec, runtime_config: Mapping[str, Any], *, source: Optional[Path]
) -> None:
    """Refuse a passthrough that also says where commands run.

    NOVA's own value would win, but a file that states two answers would be read by the next
    person as whichever one they happened to see.
    """
    terminal = runtime_config.get("terminal")
    if not sandbox.declared or not isinstance(terminal, Mapping):
        return
    clash = sorted(set(terminal) & {"backend", "env_type"})
    if clash:
        raise SpecError(
            f"sets {', '.join(clash)} while a sandbox is declared. The sandbox decides where "
            "commands run; remove one of the two",
            field="runtime_config.terminal", source=source,
        )
