"""An agent's editable declaration, plus the options a form can offer.

Deliberately **not** the same shape as ``/agents``, which is a presentation view carrying
display names, digests and sync state. This returns the fields
:data:`nova.agents.AGENT_FIELDS` accepts and nothing else, so what a form reads is exactly
what it may write back. The alternative — one payload serving both — meant a form having to
know which of its keys the write route would silently drop.

``choices`` carries option lists rather than making a form guess them: permissions come from
the tenant's own policy, toolsets from the runtime's registry, corpora from the knowledge
catalogue, channels from the channel catalogue. Every one is read from the thing that owns
it, so an option that disappeared upstream disappears here rather than lingering and failing
at save time.

The route is admin-only, because the declaration carries the agent's permissions.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from nova.agents import AGENT_FIELDS
from nova.policy import DENY, compile_policy, decide
from nova.runtime.base import AgentRuntime
from nova.spec import AgentSpec, TenantBundle


def describe(spec: AgentSpec, bundle: TenantBundle, runtime: AgentRuntime) -> dict[str, Any]:
    from nova.channels.providers import catalogue

    policy = bundle.policy
    return {
        "id": spec.id,
        "fields": {
            "name": spec.name,
            "role": spec.role,
            "description": spec.description,
            "enabled": spec.enabled,
            "model": spec.model.to_dict(),
            "tools": spec.tools.to_dict(),
            "knowledge": spec.knowledge.to_dict(),
            "permissions": list(spec.permissions),
            "approval": spec.approval.to_dict(),
            "limits": spec.limits.to_dict(),
            "delegation": spec.delegation.to_dict(),
        },
        "settable": list(AGENT_FIELDS),
        "inherited_backups": _inherited_backups(spec, bundle),
        "delegation_refused": _delegation_refused(spec, bundle, runtime),
        "choices": {
            "permissions": sorted(policy.permissions) if policy else [],
            "actions": sorted(policy.actions) if policy else [],
            "toolsets": [dict(t) for t in runtime.toolsets()],
            "knowledge": sorted(bundle.knowledge.ids),
            "channels": [{"id": p.id, "label": p.label} for p in catalogue()],
            "agents": sorted(a.id for a in bundle.agents if a.id != spec.id),
        },
    }


def _inherited_backups(spec: AgentSpec, bundle: TenantBundle) -> list[dict[str, Any]]:
    """What an unstated backup list means for this agent, resolved by the same rule the
    runtime configuration is compiled with."""
    unstated = replace(spec.model.deployment, backups=None)
    return [b.to_dict() for b in bundle.deployment.provider.merged_with(unstated).backups or ()]


def _delegation_refused(spec: AgentSpec, bundle: TenantBundle, runtime: AgentRuntime) -> str:
    """Why policy stops this agent starting subagents, or empty when it does not."""
    if not runtime.delegation_tool or not bundle.policy:
        return ""
    decision = decide(compile_policy(spec, bundle.policy).document, runtime.delegation_tool)
    return decision.reason if decision.effect == DENY else ""
