"""Translating NOVA's provider vocabulary into the runtime's.

NOVA says *endpoint*, *credential variable*, *context window*. Hermes says
``custom_providers[].base_url``, ``key_env``, ``context_length``. Every word of that
translation lives here, because ``custom_providers`` is Hermes vocabulary and an ``AgentSpec``
that contained it would make the second adapter a rewrite rather than an addition.

Two properties this file is responsible for.

**No credential is ever written.** The runtime resolves ``key_env`` through
``agent/auxiliary_client.py::_custom_provider_credential`` →
``agent/secret_scope.py::get_secret``, so only the *name* reaches the config and the value is
fetched at the point of use — under multiplexing, without borrowing another profile's. That is
strictly better than ``api_key: ${VAR}``, where expansion puts the secret into the loaded
config object. NOVA therefore emits ``key_env`` and never ``api_key``.

**A named provider is addressed by its name.** A ``custom_providers`` entry called ``scripted``
is selected by ``provider: scripted`` — not by ``provider: custom``, which resolves to nothing
and fails as "No LLM provider configured". Discovered the hard way during the live run, so the
naming is done in one place instead of being each caller's problem.
"""

from __future__ import annotations

from typing import Any, Optional

from nova.spec.deployment import ProviderSpec, env_references

#: Providers the runtime resolves natively. Anything else is a ``custom_providers`` entry.
#: Listed rather than detected because the distinction is about how the runtime *routes* a
#: name, and an endpoint is not what decides that: ``bedrock`` takes a region and no URL.
NATIVE_PROVIDERS = frozenset(
    {
        "anthropic", "openai", "bedrock", "vertex", "gemini", "azure-foundry", "openrouter",
        "deepseek", "xai", "nous", "fireworks", "ollama", "router",
    }
)

#: The variable each native provider reads its key from, for the providers where that is one
#: unambiguous name. Readiness demands it, so a deployment switched to OpenRouter reports
#: "missing OPENROUTER_API_KEY" at apply instead of failing on the first task with "No LLM
#: provider configured". Absent: ``bedrock`` and ``vertex`` (cloud identity, no key),
#: ``nous`` (OAuth), ``ollama`` (local), and providers that accept several variables
#: (``anthropic``, ``gemini``, ``router``), where demanding one would be wrong for anyone
#: using another. Cross-checked against ``hermes_cli.auth.PROVIDER_REGISTRY`` in the tests.
NATIVE_CREDENTIAL_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "xai": "XAI_API_KEY",
    "fireworks": "FIREWORKS_API_KEY",
    "azure-foundry": "AZURE_FOUNDRY_API_KEY",
}

#: The runtime refuses a model whose declared window is below this
#: (``agent/agent_init.py``: "below the minimum 64,000 required"). Surfaced as a NOVA-side
#: warning so it is caught at apply, not when the first task fails with a message about
#: context windows that reads as unrelated to the config someone just changed.
MINIMUM_CONTEXT_WINDOW = 64_000


def _use_machine_aws_role(provider: ProviderSpec, config: dict[str, Any]) -> None:
    """Let a Bedrock agent use the machine's own AWS identity.

    One gateway serves every agent, and there the runtime refuses that identity unless the
    agent's config asks for it: an EC2 or EKS role is ignored and every task and schedule fails
    with "Bedrock auth is refused for this profile". Keys in the agent's own ``.env`` still win.
    Safe because a home serves one tenant: the role is the deployment's, and its agents share it.
    """
    if "bedrock" in {provider.provider, *(route.provider for route in provider.resolved_backups())}:
        config.setdefault("bedrock", {})["ambient_credentials"] = True


def build_provider_config(provider: ProviderSpec) -> tuple[dict[str, Any], list[str]]:
    """``(config fragment, warnings)`` for one resolved provider.

    The fragment is merged into the agent's ``config.yaml``. An undeclared provider produces
    an empty fragment, which leaves the runtime's own configuration untouched — the state
    every deployment before this file existed was in.
    """
    if not provider.declared:
        return {}, []

    warnings: list[str] = []
    config: dict[str, Any] = {}

    model_section: dict[str, Any] = {}
    if provider.model:
        model_section["model"] = provider.model
    if provider.context_window is not None:
        model_section["context_length"] = provider.context_window
        if provider.context_window < MINIMUM_CONTEXT_WINDOW:
            warnings.append(
                f"context_window {provider.context_window:,} is below the "
                f"{MINIMUM_CONTEXT_WINDOW:,} the runtime requires; agents will refuse to "
                "start. Set the model's real window if the server under-reports it"
            )

    is_custom = bool(provider.provider) and provider.provider not in NATIVE_PROVIDERS
    if is_custom:
        entry: dict[str, Any] = {"name": provider.provider}
        if provider.endpoint:
            entry["base_url"] = provider.endpoint
        if provider.api_key_env:
            # The name, never the value. See the module docstring.
            entry["key_env"] = provider.api_key_env
        if provider.model:
            entry["model"] = provider.model
            entry["models"] = [provider.model]
        if provider.context_window is not None:
            entry["context_length"] = provider.context_window
        config["custom_providers"] = [entry]

        if not provider.endpoint:
            warnings.append(
                f"provider {provider.provider!r} is not one the runtime resolves natively "
                "and no endpoint is declared, so there is nowhere to send a request. Set "
                "deployment.provider.endpoint"
            )
    else:
        if provider.endpoint:
            warnings.append(
                f"provider {provider.provider!r} is resolved natively by the runtime and "
                "ignores a declared endpoint; remove it, or use a custom provider name if "
                "you meant to point at your own gateway"
            )
        if provider.api_key_env:
            # A native provider reads its own conventional variable. Naming one here would
            # look configured and change nothing, which is worse than saying so.
            conventional = NATIVE_CREDENTIAL_ENV.get(provider.provider)
            if provider.api_key_env != conventional:
                own = conventional or "the provider's own variable"
                warnings.append(
                    f"provider {provider.provider!r} resolves its own credential; "
                    f"api_key_env {provider.api_key_env!r} is recorded but the runtime will "
                    f"not read it. Provide {own} in <profile>/.env instead"
                )

    # The provider key the runtime routes by is the custom entry's NAME, not the literal
    # word "custom" — that resolves to nothing and fails as "No LLM provider configured".
    if provider.provider:
        model_section["provider"] = provider.provider
    if provider.region:
        model_section["region"] = provider.region
        if provider.provider == "bedrock":
            # The key the runtime reads (``agent/bedrock_adapter.py::
            # resolve_bedrock_runtime_region``). ``model.region`` alone is ignored, and the
            # call goes to whatever AWS_REGION says instead.
            config["bedrock"] = {"region": provider.region}
    if model_section:
        config["model"] = model_section

    chain, customs, backup_warnings = _build_backups(provider, config.get("custom_providers", []))
    if chain:
        config["fallback_providers"] = chain
    if customs:
        config["custom_providers"] = customs
    warnings.extend(backup_warnings)

    _use_machine_aws_role(provider, config)
    return config, warnings


def _build_backups(
    provider: ProviderSpec, customs: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """``(fallback_providers, custom_providers, warnings)`` for the declared backups.

    The runtime walks ``fallback_providers`` in order when the active model fails: on a
    missing or rejected credential before the first request
    (``hermes_cli/runtime_provider.py::resolve_runtime_with_fallback``) and on errors,
    limits and outages during one (``agent/chat_completion_helpers.py::
    try_activate_fallback``). It returns to the primary by itself on a later turn.
    """
    chain: list[dict[str, Any]] = []
    warnings: list[str] = []
    customs = [dict(entry) for entry in customs]
    elsewhere: list[str] = []
    for route in provider.resolved_backups():
        if not route.provider:
            warnings.append(
                f"backup model {route.model!r} names no provider and none is declared for "
                "the main model, so there is nowhere to send it; it was left out"
            )
            continue
        entry: dict[str, Any] = {"provider": route.provider, "model": route.model}
        if route.provider in NATIVE_PROVIDERS:
            if route.endpoint:
                warnings.append(
                    f"backup provider {route.provider!r} is resolved natively by the "
                    "runtime; its declared endpoint is ignored"
                )
            if route.api_key_env:
                entry["key_env"] = route.api_key_env
        else:
            named = next((c for c in customs if c.get("name") == route.provider), None)
            if named is None:
                if not route.endpoint:
                    warnings.append(
                        f"backup provider {route.provider!r} is not one the runtime resolves "
                        "natively and no endpoint is declared for it; it was left out"
                    )
                    continue
                named = {"name": route.provider, "base_url": route.endpoint, "models": []}
                if route.api_key_env:
                    named["key_env"] = route.api_key_env
                named["model"] = route.model
                customs.append(named)
            elif route.endpoint and named.get("base_url") != route.endpoint:
                warnings.append(
                    f"backup {route.model!r} gives provider {route.provider!r} a second "
                    "endpoint. A provider name has one; use another name. It was left out"
                )
                continue
            named["models"] = list(dict.fromkeys([*named.get("models", []), route.model]))
        chain.append(entry)
        if provider.provider and route.provider != provider.provider:
            elsewhere.append(route.provider)
    if elsewhere:
        warnings.append(
            f"when {provider.provider} fails, prompts go to "
            f"{', '.join(dict.fromkeys(elsewhere))} instead. Remove that backup if this "
            f"customer's data must stay with {provider.provider}"
        )
    return chain, customs, warnings


def backup_env(provider: ProviderSpec) -> tuple[str, ...]:
    """Variables the backups need that the main model does not.

    Kept apart from :func:`required_env`: an agent runs without them, so their absence is
    not "not ready". It does mean the backup will be skipped when it is needed, which the
    readiness report says as a warning.
    """
    names: list[str] = []
    for route in provider.resolved_backups():
        if route.provider in NATIVE_PROVIDERS and route.api_key_env:
            names.append(route.api_key_env)
        else:
            names.extend(required_env(route))
    needed = set(required_env(provider))
    return tuple(name for name in dict.fromkeys(names) if name not in needed)


def required_env(provider: ProviderSpec, runtime_config: Optional[dict[str, Any]] = None) -> tuple[str, ...]:
    """Variables that must exist in the worker's environment for this agent to run.

    A native provider's ``api_key_env`` is excluded: the runtime resolves those credentials
    through its own conventional variables (:data:`NATIVE_CREDENTIAL_ENV`, which *is*
    demanded where it is one unambiguous name) and never reads the name declared here, so
    demanding it would send an operator to provision a variable nothing will read — and a
    readiness report that is wrong in the safe direction still trains people to ignore it.
    ``build_provider_config`` warns about the same declaration for the same reason.
    """
    names = list(provider.required_env)
    if provider.provider in NATIVE_PROVIDERS and provider.api_key_env in names:
        names.remove(provider.api_key_env)
    conventional = NATIVE_CREDENTIAL_ENV.get(provider.provider)
    if conventional:
        # The variable the runtime actually reads, which the operator must provide.
        names.insert(0, conventional)
    for value in _strings(runtime_config or {}):
        names.extend(env_references(value, required_only=True))
    return tuple(dict.fromkeys(names))


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
