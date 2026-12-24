"""Keeping work going: backup models, subagent auto-resume, and missed schedules.

Each feature exists in the runtime already. What NOVA adds is a declaration, and the only
way that can be wrong is by not arriving: a key the runtime does not read, a value it reads
differently, or an agent that never receives it. So these tests compile with NOVA and then
ask the runtime's own code what it understood.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
import yaml

from nova.audit import AuditLog
from nova.automations.compile import compile_automation
from nova.control.auth import Principal
from nova.errors import RuntimeAdapterError, SpecError
from nova.runtime.hermes import automations as hermes_automations
from nova.runtime.hermes.adapter import HermesRuntime
from nova.runtime.hermes.materialize import build_config
from nova.runtime.hermes.provider import backup_env, build_provider_config
from nova.spec import AgentSpec
from nova.spec.automation import AutomationSpec
from nova.spec.bundle import load_bundle
from nova.spec.deployment import DeploymentSpec

EXAMPLE = "nova/examples/acme"
OPENROUTER = {"provider": "openrouter", "model": "vendor/main"}


def _provider(**fields):
    return DeploymentSpec.parse({"provider": {**OPENROUTER, **fields}}, env={}).provider


def _agent(**fields) -> AgentSpec:
    return AgentSpec.parse({"id": "a", **fields})


# -- backup models: what is declared -----------------------------------------


def test_a_backup_on_the_same_provider_needs_only_a_model():
    config, warnings = build_provider_config(_provider(backups=[{"model": "vendor/spare"}]))
    assert config["fallback_providers"] == [{"provider": "openrouter", "model": "vendor/spare"}]
    assert warnings == []


def test_the_runtime_reads_the_chain_nova_writes():
    from hermes_cli.fallback_config import describe_dropped_fallback_entries, get_fallback_chain

    config, _ = build_provider_config(
        _provider(backups=[{"model": "vendor/b"}, {"provider": "deepseek", "model": "c"}])
    )
    assert [e["model"] for e in get_fallback_chain(config)] == ["vendor/b", "c"]
    assert describe_dropped_fallback_entries(config) == []


def test_no_backups_writes_no_key():
    assert "fallback_providers" not in build_provider_config(_provider())[0]


def test_a_backup_equal_to_the_main_model_is_not_a_backup():
    config, _ = build_provider_config(_provider(backups=[{"model": "vendor/main"}]))
    assert "fallback_providers" not in config


def test_a_backup_on_another_provider_never_inherits_the_main_credential():
    provider = DeploymentSpec.parse({"provider": {
        "provider": "own-gw", "model": "m", "endpoint": "https://gw/v1", "api_key_env": "GW_KEY",
        "backups": [{"provider": "spare", "model": "s", "endpoint": "https://spare/v1"}],
    }}, env={}).provider
    config, warnings = build_provider_config(provider)
    spare = next(c for c in config["custom_providers"] if c["name"] == "spare")
    assert spare["base_url"] == "https://spare/v1"
    assert "key_env" not in spare
    assert any("prompts go to spare" in w for w in warnings)


def test_a_second_model_on_a_custom_gateway_shares_its_entry():
    provider = DeploymentSpec.parse({"provider": {
        "provider": "own-gw", "model": "m", "endpoint": "https://gw/v1", "api_key_env": "GW_KEY",
        "backups": [{"model": "m2"}],
    }}, env={}).provider
    config, _ = build_provider_config(provider)
    assert [c["name"] for c in config["custom_providers"]] == ["own-gw"]
    assert config["custom_providers"][0]["models"] == ["m", "m2"]
    assert config["fallback_providers"] == [{"provider": "own-gw", "model": "m2"}]


def test_a_backup_with_nowhere_to_go_is_left_out_and_said():
    config, warnings = build_provider_config(
        _provider(backups=[{"provider": "typo-router", "model": "x"}])
    )
    assert "fallback_providers" not in config
    assert any("typo-router" in w and "left out" in w for w in warnings)


@pytest.mark.parametrize("bad", ["vendor/x", [{"provider": "deepseek"}], ["vendor/x"],
                                 [{"model": "x", "modle": "y"}], [{"model": "x"}] * 6])
def test_a_malformed_backup_list_is_refused(bad):
    with pytest.raises(SpecError, match="backups"):
        _provider(backups=bad)


def test_a_credential_in_a_backup_is_refused():
    with pytest.raises(SpecError, match="credential"):
        _provider(backups=[{"model": "x", "api_key_env": "sk-or-v1-abcdef"}])


def test_the_passthrough_cannot_set_the_chain_behind_novas_back():
    with pytest.raises(SpecError, match="fallback_providers"):
        DeploymentSpec.parse({"runtime_config": {"fallback_providers": []}}, env={})


# -- backup models: who gets them --------------------------------------------


def _chain(tenant, agent_model):
    spec = _agent(model=agent_model)
    config = build_config(spec, provider=tenant.merged_with(spec.model.deployment))
    return [(e["provider"], e["model"]) for e in config.get("fallback_providers", [])]


def test_an_agent_inherits_the_tenants_backups():
    tenant = _provider(backups=[{"model": "vendor/spare"}])
    assert _chain(tenant, {"name": "vendor/cheap"}) == [("openrouter", "vendor/spare")]


def test_an_agent_pinned_to_another_provider_does_not_inherit():
    """``bedrock`` on one agent is a data-residency decision. A tenant-wide OpenRouter
    backup must not undo it on the first outage."""
    tenant = _provider(backups=[{"model": "vendor/spare"}])
    assert _chain(tenant, {"provider": "bedrock", "name": "eu.model"}) == []


def test_an_agent_can_state_its_own_or_none():
    tenant = _provider(backups=[{"model": "vendor/spare"}])
    assert _chain(tenant, {"backups": [{"model": "vendor/own"}]}) == [("openrouter", "vendor/own")]
    assert _chain(tenant, {"backups": []}) == []


def test_a_missing_backup_key_warns_without_blocking_the_agent(tmp_path):
    deployment = DeploymentSpec.parse(
        {"provider": {**OPENROUTER, "backups": [{"provider": "deepseek", "model": "d"}]}}, env={}
    )
    assert backup_env(deployment.provider) == ("DEEPSEEK_API_KEY",)
    profile = tmp_path / "profiles" / "a"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("OPENROUTER_API_KEY=x\n")
    report = HermesRuntime(home=tmp_path).deployment_readiness(_agent(), deployment)
    assert report["ready"] is True
    assert any("DEEPSEEK_API_KEY" in w for w in report["warnings"])


def test_a_bedrock_region_reaches_the_key_the_runtime_reads():
    from agent.bedrock_adapter import resolve_bedrock_runtime_region

    provider = DeploymentSpec.parse(
        {"provider": {"provider": "bedrock", "model": "m", "region": "eu-west-2"}}, env={}
    ).provider
    assert resolve_bedrock_runtime_region(build_provider_config(provider)[0]) == "eu-west-2"


# -- a deployment change reaches agents that already exist -------------------


def _materialize(runtime, spec, deployment):
    return runtime.materialize_agent(
        spec, audit=AuditLog(runtime.state_location / "audit.jsonl", tenant_id="t"),
        correlation_id="c", deployment=deployment,
    )


def test_a_new_provider_reaches_an_existing_agent(tmp_path):
    runtime = HermesRuntime(home=tmp_path)
    before = DeploymentSpec.parse({"provider": {"provider": "bedrock", "model": "m"}}, env={})
    after = DeploymentSpec.parse(
        {"provider": {**OPENROUTER, "backups": [{"model": "vendor/spare"}]}}, env={}
    )
    _materialize(runtime, _agent(), before)
    assert _materialize(runtime, _agent(), before).changed is False
    assert _materialize(runtime, _agent(), after).changed is True
    config = yaml.safe_load((tmp_path / "profiles/a/config.yaml").read_text())
    assert config["model"]["provider"] == "openrouter"
    assert config["fallback_providers"][0]["model"] == "vendor/spare"
    assert _materialize(runtime, _agent(), after).changed is False


def test_a_marker_from_before_the_fingerprint_rewrites_once(tmp_path):
    runtime = HermesRuntime(home=tmp_path)
    _materialize(runtime, _agent(), DeploymentSpec())
    marker = tmp_path / "profiles/a/nova-agent.json"
    data = json.loads(marker.read_text())
    del data["written"]
    marker.write_text(json.dumps(data))
    assert _materialize(runtime, _agent(), DeploymentSpec()).changed is True
    assert _materialize(runtime, _agent(), DeploymentSpec()).changed is False


def test_keys_the_runtime_adds_do_not_cause_a_rewrite(tmp_path):
    runtime = HermesRuntime(home=tmp_path)
    _materialize(runtime, _agent(), DeploymentSpec())
    config = tmp_path / "profiles/a/config.yaml"
    config.write_text(config.read_text() + "_config_version: 99\n")
    assert _materialize(runtime, _agent(), DeploymentSpec()).changed is False


# -- auto-resume -------------------------------------------------------------


def test_auto_resume_is_off_unless_declared(tmp_path, monkeypatch):
    assert "auto_resume" not in build_config(_agent())["delegation"]


def test_the_runtime_sees_auto_resume_and_its_deadline(tmp_path, monkeypatch):
    from agent.subagents import auto_resume

    spec = _agent(limits={"delegation": {"auto_resume": True, "auto_resume_deadline_minutes": 90}})
    runtime = HermesRuntime(home=tmp_path)
    _materialize(runtime, spec, DeploymentSpec())
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profiles/a"))
    assert auto_resume.enabled() is True
    assert auto_resume._deadline_s() == 90 * 60


def test_a_deadline_without_auto_resume_is_refused():
    with pytest.raises(SpecError, match="auto_resume"):
        _agent(limits={"delegation": {"auto_resume_deadline_minutes": 90}})


def test_the_resume_switch_is_not_presented_as_a_limit():
    from nova.policy.limits import ENFORCING_CLASSES
    from nova.runtime.hermes.limits import enforcement_of

    assert enforcement_of("delegation.auto_resume") not in ENFORCING_CLASSES


# -- missed schedules --------------------------------------------------------


def _automation(**fields) -> AutomationSpec:
    return AutomationSpec.parse({
        "id": "nightly", "title": "Nightly", "agent": "operations",
        "schedule": "every 1 hour", "objective": "Check the ledger.", **fields,
    })


def _create(home, **fields):
    compiled = compile_automation(_automation(**fields), load_bundle(EXAMPLE))
    return hermes_automations.create(home, "operations", compiled)


def _due_after_five_hours_down(home, job_id):
    """What the runtime's own scan does with this job when it comes back."""
    from cron import jobs
    from hermes_time import now

    with jobs.use_cron_store(home):
        stored = jobs.load_jobs()
        stored[0]["next_run_at"] = (now() - timedelta(hours=5)).isoformat()
        jobs.save_jobs(stored)
        return [job["id"] for job in jobs.get_due_jobs()] == [job_id]


@pytest.mark.parametrize("choice, runs", [("run_once", True), ("skip", False)])
def test_the_runtime_obeys_the_missed_run_choice(tmp_path, choice, runs):
    view = _create(tmp_path, if_missed=choice)
    assert view.if_missed == choice
    assert _due_after_five_hours_down(tmp_path, view.automation_id) is runs


def test_the_choice_can_be_changed_on_an_existing_schedule(tmp_path):
    view = _create(tmp_path, if_missed="run_once")
    changed = hermes_automations.update(
        tmp_path, "operations", view.automation_id, {"if_missed": "skip"}
    )
    assert changed.if_missed == "skip"
    assert _due_after_five_hours_down(tmp_path, view.automation_id) is False
    cleared = hermes_automations.update(
        tmp_path, "operations", view.automation_id, {"if_missed": ""}
    )
    assert cleared.if_missed == ""


def test_an_unknown_choice_is_refused(tmp_path):
    with pytest.raises(SpecError, match="if_missed"):
        _automation(if_missed="later")
    view = _create(tmp_path)
    with pytest.raises(RuntimeAdapterError, match="if_missed"):
        hermes_automations.update(tmp_path, "operations", view.automation_id, {"if_missed": "later"})


def test_an_automation_that_says_nothing_keeps_its_digest():
    assert "if_missed" not in _automation().to_dict()


# -- through the Control API -------------------------------------------------


@pytest.fixture
def control(tmp_path, monkeypatch):
    """A bundle of our own, because these routes write to it."""
    import shutil

    from nova.control import ControlAPI

    root = tmp_path / "bundle"
    shutil.copytree(EXAMPLE, root)
    path = root / "deployment.yaml"
    document = yaml.safe_load(path.read_text())
    document["provider"] = {**OPENROUTER, "backups": [{"model": "vendor/spare"}]}
    path.write_text(yaml.safe_dump(document))
    home = tmp_path / "home"
    home.mkdir()
    audit = AuditLog(tmp_path / "audit.jsonl", tenant_id="acme")
    return ControlAPI(load_bundle(root), HermesRuntime(home=home), audit=audit), home


def _config(home):
    return yaml.safe_load((home / "profiles/operations/config.yaml").read_text())


def _update(api, **fields):
    response = api.write("/platform/v1/agents/operations/update", Principal(name="t", role="admin"), {"fields": fields})
    assert response.status == 200, response.body


def test_the_screen_can_say_what_an_agent_inherits(control):
    api, _ = control
    body = api.handle("/platform/v1/agents/operations/config").body
    assert [b["model"] for b in body["inherited_backups"]] == ["vendor/spare"]


def test_saving_backups_and_auto_resume_reaches_the_runtime(control):
    api, home = control
    _update(api, model={"backups": [{"model": "vendor/own"}]})
    assert _config(home)["fallback_providers"] == [{"provider": "openrouter", "model": "vendor/own"}]
    _update(api, limits={"delegation": {"auto_resume": True}})
    assert _config(home)["delegation"]["auto_resume"] is True
    _update(api, model={"backups": []}, limits={})
    assert "fallback_providers" not in _config(home)
    assert "auto_resume" not in _config(home)["delegation"]


def test_apply_says_where_a_backup_sends_prompts(control):
    from nova.apply import apply_bundle

    api, home = control
    path = api.bundle.root / "deployment.yaml"
    document = yaml.safe_load(path.read_text())
    document["provider"]["backups"] = [{"provider": "deepseek", "model": "d"}]
    path.write_text(yaml.safe_dump(document))
    report = apply_bundle(load_bundle(api.bundle.root), HermesRuntime(home=home), audit=api.audit)
    assert any("prompts go to deepseek" in w for w in report.warnings)
    assert any("DEEPSEEK_API_KEY" in w for w in report.warnings)


def test_auto_resume_on_an_agent_that_cannot_delegate_is_said(control):
    """Found by running it: the switch was on, the runtime read it, and the agent's own
    allow-list refused every attempt to start a helper."""
    api, _ = control
    config = lambda: api.handle("/platform/v1/agents/operations/config").body
    assert "delegate_task" in config()["delegation_refused"]
    resume = {"delegation": {"auto_resume": True}}

    def warnings(**fields):
        from nova.policy import compile_policy
        from nova.runtime.hermes.materialize import warnings_for

        spec = _agent(permissions=["read_inventory"], limits=resume, **fields)
        return [w for w in warnings_for(spec, compile_policy(spec, api.bundle.policy)) if "auto_resume" in w]

    assert warnings()
    assert not warnings(tools={"allow": ["delegate_task"]})
    _update(api, tools={"allow": ["delegate_task"]})
    assert config()["delegation_refused"] == ""
