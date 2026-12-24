"""One image, three ways to run it: a server with Docker, Kubernetes, and AWS.

Most of these pin something that was broken on a running container, cluster or mock AWS and
looked fine in the source.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nova.cli import main as nova_main
from nova.credentials import SYNC_RECORD, sync_from_environment
from nova.errors import NovaError
from nova.runtime import get_runtime
from nova.scaffold import create
from nova.spec import load_bundle

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SUPERVISE = DEPLOY / "docker" / "supervise.py"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs inside a Linux container")


# --- the starter bundle -------------------------------------------------------------------


def test_a_starter_bundle_is_valid_and_denies_by_default(tmp_path):
    bundle = load_bundle(create(
        tmp_path / "bundle", tenant_id="acme", provider="bedrock",
        model="eu.anthropic.claude-sonnet-5-5", region="eu-west-2"))
    assert bundle.tenant_id == "acme"
    assert [agent.id for agent in bundle.agents] == ["assistant"]
    assert bundle.deployment.provider.region == "eu-west-2"
    assert bundle.policy.unlisted_tool == "deny"


def test_a_starter_bundle_never_replaces_an_existing_one(tmp_path):
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle" / "organization.yaml").write_text("tenant_id: mine\n")
    with pytest.raises(NovaError, match="not empty"):
        create(tmp_path / "bundle", tenant_id="acme")
    assert (tmp_path / "bundle" / "organization.yaml").read_text() == "tenant_id: mine\n"


def test_a_refused_starter_bundle_leaves_nothing_behind(tmp_path):
    with pytest.raises(NovaError):
        create(tmp_path / "new" / "bundle", tenant_id="Not A Valid Id")
    assert list((tmp_path / "new").iterdir()) == []


# --- keys given to the container ----------------------------------------------------------


@pytest.fixture
def shop(tmp_path):
    bundle_path = create(
        tmp_path / "bundle", tenant_id="shop", provider="anthropic", model="claude-sonnet-5-5")
    home = tmp_path / "home"
    assert nova_main(["--home", str(home), "apply", str(bundle_path)]) == 0
    bundle = load_bundle(bundle_path)
    runtime = get_runtime("hermes", home=home, tenant_id="shop")
    env_file = home / "profiles" / "assistant" / ".env"

    def sync(**environ):
        return sync_from_environment(bundle, runtime, environ, home / "nova" / SYNC_RECORD)

    return sync, env_file, home / "nova" / SYNC_RECORD


def test_an_agent_gets_only_the_keys_it_declares(shop):
    sync, env_file, record = shop
    assert sync(ANTHROPIC_API_KEY="sk-one", LD_PRELOAD="/evil.so", OPENAI_API_KEY="other") == {
        "assistant": ("ANTHROPIC_API_KEY",)}
    assert "sk-one" in env_file.read_text()
    assert "evil" not in env_file.read_text() and "other" not in env_file.read_text()
    assert "sk-one" not in record.read_text()


def test_a_rotated_key_reaches_the_agent_and_a_repeat_writes_nothing(shop):
    sync, env_file, _ = shop
    sync(ANTHROPIC_API_KEY="sk-one")
    assert sync(ANTHROPIC_API_KEY="sk-one") == {}
    assert sync(ANTHROPIC_API_KEY='sk "two"\\') == {"assistant": ("ANTHROPIC_API_KEY",)}
    assert "sk-one" not in env_file.read_text()
    assert sync(ANTHROPIC_API_KEY='sk "two"\\') == {}


def test_a_key_a_person_set_for_one_agent_is_kept(shop):
    sync, env_file, _ = shop
    env_file.write_text("ANTHROPIC_API_KEY=set-by-hand\n")
    assert sync(ANTHROPIC_API_KEY="sk-container") == {}
    assert "set-by-hand" in env_file.read_text()


# --- the supervisor -----------------------------------------------------------------------


def _supervise(dashboard: str, worker: str, **env) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(SUPERVISE), "--", sys.executable, "-c", dashboard,
         "--", sys.executable, "-c", worker],
        stderr=subprocess.PIPE, text=True, env={**os.environ, **env})


def _wait_for(check, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


SLEEP = "import time; time.sleep(60)"


@posix_only
def test_the_container_stops_when_the_dashboard_does():
    process = _supervise("raise SystemExit(3)", SLEEP)
    _, errors = process.communicate(timeout=30)
    assert process.returncode == 3
    assert "dashboard stopped (exit 3)" in errors


@posix_only
def test_a_worker_that_dies_is_started_again_and_the_dashboard_stays(tmp_path):
    starts = tmp_path / "starts"
    process = _supervise(SLEEP, f"open({str(starts)!r}, 'a').write('x'); raise SystemExit(1)")
    try:
        _wait_for(lambda: starts.exists() and len(starts.read_text()) >= 2)
        assert process.poll() is None
    finally:
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=30)
    assert process.returncode == 0


@posix_only
def test_a_stop_reaches_the_worker_so_it_can_put_work_down(tmp_path):
    ready, saved = tmp_path / "ready", tmp_path / "saved"
    worker = (
        "import signal, sys, time\n"
        f"def stop(*_): open({str(saved)!r}, 'w').write('yes'); sys.exit(0)\n"
        f"signal.signal(signal.SIGTERM, stop); open({str(ready)!r}, 'w').close(); time.sleep(60)")
    process = _supervise(SLEEP, worker)
    _wait_for(ready.exists)
    process.send_signal(signal.SIGTERM)
    process.communicate(timeout=30)
    assert process.returncode == 0
    assert saved.read_text() == "yes"


@posix_only
def test_a_worker_that_ignores_the_stop_is_killed(tmp_path):
    ready = tmp_path / "ready"
    process = _supervise(
        SLEEP,
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"open({str(ready)!r}, 'w').close(); time.sleep(60)",
        NOVA_STOP_GRACE="0.5")
    _wait_for(ready.exists)
    process.send_signal(signal.SIGTERM)
    _, errors = process.communicate(timeout=30)
    assert "killing it" in errors


# --- the image ----------------------------------------------------------------------------


def test_the_runtime_image_runs_as_nobody_special_and_shares_the_worker():
    dockerfile = (DEPLOY / "docker" / "Dockerfile.nova-runtime").read_text()
    assert "USER 10001:10001" in dockerfile
    assert 'CMD ["up"]' in dockerfile
    # `docker exec nova hermes ...` must read the same state the worker does.
    assert "HERMES_HOME=/var/lib/nova/home" in dockerfile
    assert "hermes gateway run" in (DEPLOY / "docker" / "entrypoint.sh").read_text()


def test_secrets_and_terraform_state_stay_out_of_the_image():
    ignored = (DEPLOY / "docker" / "Dockerfile.nova-runtime.dockerignore").read_text().split("\n")
    assert {"**/.env", "**/*.pem", "**/*.key", "**/*.tfvars", "**/*.tfstate*", "bundles", ".git"} <= set(ignored)


def test_the_stop_times_leave_room_for_the_supervisor():
    grace = float(re.search(r"^GRACE_SECONDS = ([\d.]+)", SUPERVISE.read_text(), re.MULTILINE).group(1))
    chart = (DEPLOY / "kubernetes/nova/templates/nova.yaml").read_text()
    assert int(re.search(r"terminationGracePeriodSeconds: (\d+)", chart).group(1)) > grace
    for path in ("install.sh", "aws/user_data.sh.tftpl"):
        assert int(re.search(r"--stop-timeout (\d+)", (DEPLOY / path).read_text()).group(1)) > grace


# --- the installer ------------------------------------------------------------------------


def _install(*args: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(DEPLOY / "install.sh"), *args], capture_output=True, text=True, timeout=30,
        env={**os.environ, **env}, stdin=subprocess.DEVNULL, check=False)


@posix_only
@pytest.mark.parametrize("args, message", [
    ((), "--tenant is required"),
    (("--tenant", "Acme Ltd"), "--tenant is required"),
    (("--tenant", "acme", "--provider", "bedrock", "--model", "m"), "bedrock needs --region"),
    (("--tenant", "acme", "--provider", "anthropic"), "--provider needs --model"),
])
def test_the_installer_refuses_what_could_not_work(args, message):
    done = _install(*args)
    assert done.returncode == 1
    assert message in done.stderr


def _fake_docker(tmp_path: Path) -> Path:
    """Containers as files, so replacing and putting back can be followed without Docker."""
    binary = tmp_path / "bin" / "docker"
    binary.parent.mkdir()
    binary.write_text("""#!/usr/bin/env bash
cd "$FAKE_STATE"; echo "$*" >> calls
last="${!#}"
case "$1" in
  info|pull|logs) exit 0 ;;
  image) exit 0 ;;
  container) [ -f "c-$3" ] ;;
  run) while [ "$1" != --name ]; do shift; done; echo "$last" > "c-$2" ;;
  rename) mv "c-$2" "c-$3" ;;
  rm) rm "c-$last" ;;
  inspect) echo "true 0" ;;
  exec) ! grep -q broken "c-$2" ;;
esac
""")
    binary.chmod(0o755)
    (tmp_path / "state").mkdir()
    return binary.parent


@posix_only
@pytest.mark.skipif(sys.platform != "linux", reason="installs on Linux only")
def test_an_update_that_fails_puts_the_old_version_back(tmp_path):
    env = {
        "PATH": f"{_fake_docker(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path / "state"), "NOVA_CONFIG_DIR": str(tmp_path / "config"),
        "MY_KEY": "sk-secret",
    }
    common = ("--tenant", "acme", "--port", "59871", "--wait", "3")
    first = _install(*common, "--key", "MY_KEY", "--image", "nova:good", **env)
    assert first.returncode == 0, first.stderr
    settings = tmp_path / "config" / "acme.env"
    assert "MY_KEY=sk-secret" in settings.read_text()
    assert settings.stat().st_mode & 0o077 == 0

    second = _install(*common, "--image", "nova:broken", **env)
    assert second.returncode == 1
    assert "previous version is running again" in second.stderr
    assert [p.name for p in (tmp_path / "state").glob("c-*")] == ["c-nova-acme"]
    assert (tmp_path / "state" / "c-nova-acme").read_text() == "nova:good\n"

    calls = (tmp_path / "state" / "calls").read_text()
    assert "sk-secret" not in calls + first.stdout + first.stderr  # visible in `ps` otherwise
    assert "--publish" not in calls and "volume rm" not in calls


# --- Kubernetes ---------------------------------------------------------------------------


def test_the_chart_never_runs_two_pods_on_one_database():
    chart = (DEPLOY / "kubernetes/nova/templates/nova.yaml").read_text()
    assert "kind: StatefulSet" in chart
    assert re.search(r"^  replicas: 1$", chart, re.MULTILINE)
    assert "replicaCount" not in (DEPLOY / "kubernetes/nova/values.yaml").read_text()


def test_the_chart_exposes_nothing_and_runs_locked_down():
    chart = (DEPLOY / "kubernetes/nova/templates/nova.yaml").read_text()
    for line in ("runAsNonRoot: true", "readOnlyRootFilesystem: true", "drop: [ALL]",
                 "allowPrivilegeEscalation: false", "automountServiceAccountToken: false",
                 "policyTypes: [Ingress]", "clusterIP: None"):
        assert line in chart
    for exposed in ("kind: Ingress\n", "LoadBalancer", "NodePort", "hostNetwork", "hostPath"):
        assert exposed not in chart


# --- AWS ----------------------------------------------------------------------------------


def _aws(name: str) -> str:
    return (DEPLOY / "aws" / name).read_text()


def test_the_boundary_lets_the_host_register_with_session_manager():
    """The boundary caps the managed policy, and Session Manager is the only way in."""
    text = _aws("iam.tf")
    boundary = text[text.index('"runtime_boundary"'):text.index('"runtime"', text.index('"runtime_boundary"') + 20)]
    assert '"ssm:UpdateInstanceInformation"' in boundary


def test_a_cross_region_model_is_granted_as_an_inference_profile():
    """Granting ``foundation-model/eu.anthropic...`` is AccessDenied on every call."""
    main = _aws("main.tf")
    assert ":inference-profile/${id}" in main
    assert "if !contains(local.bedrock_profile_ids, id)" in main
    assert 'variable = "bedrock:InferenceProfileArn"' in _aws("iam.tf")


def test_the_host_waits_for_its_volume_before_deciding_it_is_blank():
    """Terraform attaches the volume after the host has started booting."""
    boot = _aws("user_data.sh.tftpl")
    assert boot.index("retry 60 state_device") < boot.index("mkfs -t xfs")
    assert '[ "$found" -eq 2 ]' in boot
    assert "RequiresMountsFor=${state_mount}" in boot


def test_the_example_uses_a_model_id_that_is_a_profile():
    ids = re.findall(r'"([\w.-]*anthropic[\w.:-]*)"', _aws("terraform.tfvars.example"))
    assert ids and all(re.match(r"(global|us|eu|apac|au|jp)\.", name) for name in ids)


def test_bedrock_agents_are_told_to_use_the_machines_role(tmp_path):
    """Without it the worker refuses the role: every task and schedule failed on AWS."""
    import yaml

    for provider, model, expected in (
        ("bedrock", "eu.anthropic.claude-sonnet-5-5", True), ("anthropic", "claude-sonnet-5-5", None)):
        base = tmp_path / provider
        bundle = create(base / "bundle", tenant_id="acme", provider=provider, model=model, region="eu-west-2")
        assert nova_main(["--home", str(base / "home"), "apply", str(bundle)]) == 0
        config = yaml.safe_load((base / "home/profiles/assistant/config.yaml").read_text())
        assert (config.get("bedrock") or {}).get("ambient_credentials") is expected
