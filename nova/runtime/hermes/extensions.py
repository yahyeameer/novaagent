"""The MCP servers NOVA approves, and the plugin inventory the runtime publishes.

``mcp_servers.yaml`` beside this module is the MCP list. The runtime used to publish one
(``hermes_cli.mcp_catalog``) and NOVA read it; Hermes 1.0 deleted it, so NOVA owns the list
now. Presence there is the approval signal: there is no community tier. How a server is
*written* into a profile is still the runtime's (``hermes_cli.mcp_config``).

``hermes_cli.plugins_discovery.collect_directory_manifests()`` reads every plugin manifest
in full discovery order **without loading or mutating anything**, which is exactly what a
read-only control plane needs. Its sibling ``gate_manifest`` is what decides at runtime
whether a manifest actually loads, and the ``kind``/``source`` pair this module carries
through is what that decision is made of.

This module is in ``nova/runtime/hermes/`` because it imports the runtime, and that is the
only package allowed to (``tests/platform/test_boundaries.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

#: The approved MCP servers, shipped with NOVA.
MCP_SERVERS_FILE = Path(__file__).with_name("mcp_servers.yaml")


def discover() -> dict[str, Any]:
    """Everything this deployment could grant, as plain rows.

    Plain dicts rather than NOVA types so this module stays a translator. Failures are
    reported in ``detail`` rather than raised: a control plane that cannot list MCP servers
    should say so on one panel, not fail to start.
    """
    mcp, mcp_detail = _mcp_rows()
    plugins, plugin_detail = _plugin_rows()
    return {
        "mcp": mcp,
        "plugins": plugins,
        "detail": "; ".join(part for part in (mcp_detail, plugin_detail) if part),
    }


def _mcp_servers() -> dict[str, dict[str, Any]]:
    """The approved servers by id. Raises when the shipped file is unusable."""
    loaded = yaml.safe_load(MCP_SERVERS_FILE.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{MCP_SERVERS_FILE.name} is not a mapping")
    return loaded


def _mcp_rows() -> tuple[list[dict], str]:
    try:
        servers = _mcp_servers()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [], f"the MCP catalogue could not be read: {exc}"
    return [
        {
            "id": server_id,
            "description": entry.get("description", ""),
            "source": entry.get("source", ""),
            "transport": "http",
            "auth": entry.get("auth", "none"),
            "url": entry["url"],
            # HTTP servers only: nothing in the list clones or builds on the host.
            "installs": False,
            # The variables an operator would actually have to set. The runtime reads
            # ``Authorization: Bearer ${MCP_<NAME>_API_KEY}``, so that name is offered:
            # any other would store a value nothing looks at.
            "credentials": _credential_rows(server_id, entry),
        }
        for server_id, entry in sorted(servers.items())
    ], ""


def _credential_rows(server_id: str, entry: dict[str, Any]) -> list[dict]:
    """The environment variables one catalogue entry needs, as the runtime names them."""
    if entry.get("auth") != "api_key":
        # OAuth stores a consent, not a variable; ``none`` needs nothing. Offering a field
        # for either would invite somebody to paste a token into a file nothing reads.
        return []
    try:
        from hermes_cli.mcp_config import _env_key_for_server
    except Exception:  # pragma: no cover — runtime not importable
        return []
    return [{
        "name": _env_key_for_server(server_id),
        "prompt": f"API key for the {server_id} MCP server",
        "required": True, "secret": True,
    }]


def _plugin_rows() -> tuple[list[dict], str]:
    try:
        from hermes_cli.plugins_discovery import collect_directory_manifests
        from hermes_cli.plugins_manifest import manifest_key
    except Exception as exc:  # pragma: no cover — runtime not importable
        return [], f"the plugin registry could not be read: {exc}"

    try:
        manifests = collect_directory_manifests()
    except Exception as exc:
        return [], f"the plugin registry could not be read: {exc}"

    rows = []
    for manifest in manifests:
        rows.append(
            {
                # The KEY, not the name. ``plugins.enabled`` is matched against both, but
                # the key is what is unique: two categories both ship a ``firecrawl``.
                "id": manifest_key(manifest),
                "name": getattr(manifest, "name", "") or "",
                "description": getattr(manifest, "description", "") or "",
                "kind": getattr(manifest, "kind", "") or "",
                "source": getattr(manifest, "source", "") or "",
                "version": str(getattr(manifest, "version", "") or ""),
                "tools": list(getattr(manifest, "provides_tools", ()) or ()),
                "credentials": [
                    # ``requires_env`` is a list of names; the manifest states nothing
                    # about whether each is a secret, so both default to the safe answer.
                    {"name": str(name), "prompt": "", "required": True, "secret": True}
                    for name in (getattr(manifest, "requires_env", ()) or ())
                ],
            }
        )
    return rows, ""


def server_config(server_id: str) -> tuple[dict[str, Any], str]:
    """The ``mcp_servers.<id>`` block for one catalogue entry, or a refusal.

    The auth header is built by the runtime's own ``hermes_cli.mcp_config`` helper rather
    than here, so NOVA and ``hermes mcp add`` agree on which variable holds the key.
    Returns ``({}, reason)`` when the server cannot be compiled.
    """
    try:
        entry = _mcp_servers().get(server_id)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return {}, f"the MCP catalogue could not be read: {exc}"
    if entry is None:
        return {}, f"{server_id!r} is not in NOVA's MCP catalogue"

    config: dict[str, Any] = {"url": entry["url"]}
    auth = entry.get("auth", "none")
    if auth == "oauth":
        config["auth"] = "oauth"
        if entry.get("oauth"):
            config["oauth"] = dict(entry["oauth"])
    elif auth == "api_key":
        try:
            from hermes_cli.mcp_config import _bearer_auth_headers
        except Exception as exc:  # pragma: no cover — runtime not importable
            return {}, f"{server_id!r} could not be compiled: {exc}"
        config["headers"] = _bearer_auth_headers(server_id)
    return config, ""


def credential_env_for(server_id: str) -> tuple[list[dict[str, Any]], str]:
    """Which environment variables a granted MCP server needs.

    An HTTP server authenticating with an API key stores ``Authorization: Bearer
    ${MCP_<NAME>_API_KEY}`` in its config block and keeps the value in the profile's
    ``.env`` — so the variable NOVA must be able to write is the one the runtime's own
    :func:`hermes_cli.mcp_config._env_key_for_server` names, not one NOVA invents.
    """
    try:
        entry = _mcp_servers().get(server_id)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [], f"the MCP catalogue could not be read: {exc}"
    if entry is None:
        return [], f"{server_id!r} is not in NOVA's MCP catalogue"
    return _credential_rows(server_id, entry), ""
