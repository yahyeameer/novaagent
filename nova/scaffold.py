"""``nova init`` — a small, valid tenant bundle to start from.

A server with no bundle cannot serve anything, and writing six YAML files by hand is a poor
first step. Copying ``nova/examples/acme`` is worse: it carries another company's agents,
channels and buckets, and whoever forgets to delete one ships it.

What this writes is deliberately minimal: one agent, deny-by-default tools, no channels, no
integrations and no credentials. It is checked with :func:`nova.spec.load_bundle` before it
is put in place, so a value that would be refused later is refused now.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

from nova.errors import NovaError
from nova.spec import load_bundle

_PERSONA = """\
You are the assistant for {name}.

Do the work you are given, using only the tools you have. Say plainly what you did, what you
could not do, and what you are unsure about. Ask when a request can mean two things.
"""


def _documents(
    *, tenant_id: str, name: str, provider: str, model: str, region: str,
    endpoint: str, api_key_env: str,
) -> dict[str, dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {
        "organization.yaml": {"tenant_id": tenant_id, "legal_name": name},
        "identity.yaml": {"product_name": f"{name} Assistant", "company_name": name},
        "policy.yaml": {
            "permissions": {
                "read_files": {
                    "description": "Read and search files in the agent's own workspace",
                    "tools": ["read_file", "search_files"],
                },
                "write_files": {
                    "description": "Create and change files in the agent's own workspace",
                    "tools": ["write_file", "patch"],
                },
            },
            "defaults": {"unlisted_tool": "deny"},
        },
        "agents/assistant.yaml": {
            "id": "assistant",
            "name": f"{name} Assistant",
            "role": "assistant",
            "description": "General assistant. Edit this file or use the dashboard to change it.",
            "enabled": True,
            "instructions": "prompts/assistant.md",
            "tools": {"toolsets": ["file"]},
            "permissions": ["read_files", "write_files"],
            "limits": {"max_concurrent_tasks": 2, "max_task_runtime_seconds": 1800, "max_turns": 40},
        },
    }
    if region:
        documents["organization.yaml"]["region"] = region
    settings = {
        "provider": provider, "model": model, "endpoint": endpoint, "api_key_env": api_key_env,
        # Only Bedrock is regional here. Another provider would carry a key nothing reads.
        "region": region if provider == "bedrock" else "",
    }
    declared = {key: value for key, value in settings.items() if value}
    if provider or model:
        documents["deployment.yaml"] = {"provider": declared}
    return documents


def create(
    destination: Path,
    *,
    tenant_id: str,
    name: str = "",
    provider: str = "",
    model: str = "",
    region: str = "",
    endpoint: str = "",
    api_key_env: str = "",
) -> Path:
    """Write a starter bundle at ``destination``. Never overwrites an existing one."""
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise NovaError(f"{destination} already exists and is not empty; nothing was written")
    if bool(provider) != bool(model):
        raise NovaError("a provider and a model go together; give both or neither")
    if provider == "bedrock" and not region:
        raise NovaError("Bedrock needs a region, e.g. eu-west-2")

    name = name or re.sub(r"[-_]+", " ", tenant_id).title()
    documents = _documents(
        tenant_id=tenant_id, name=name, provider=provider, model=model, region=region,
        endpoint=endpoint, api_key_env=api_key_env,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Built beside the destination and moved into place, so an interrupted run never leaves
    # half a bundle that the next start would take for a real one.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".nova-init-") as scratch:
        staged = Path(scratch) / "bundle"
        for relative, document in documents.items():
            path = staged / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")
        prompt = staged / "prompts" / "assistant.md"
        prompt.parent.mkdir(parents=True, exist_ok=True)
        prompt.write_text(_PERSONA.format(name=name), encoding="utf-8")
        load_bundle(staged)
        if destination.is_dir():
            destination.rmdir()
        staged.rename(destination)
    return destination
