"""The control-plane image carries everything the control plane imports.

``Dockerfile.nova`` copies runtime packages by name. An upstream sync that splits a package
leaves the source tree working and the image broken: it builds, starts, answers its health
check and cannot read the board. That is invisible until it is on a customer's host.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "deploy" / "docker" / "Dockerfile.nova"

#: What the control plane reaches for once it is serving. Each is imported lazily.
_LOAD = """
import json, sys
import nova.cli, nova.control.server, nova.runtime.hermes
import hermes_cli.kanban_db, hermes_cli.kanban_db_connect, hermes_cli.config
import hermes_cli.mcp_config, hermes_cli.plugins_discovery, hermes_cli.plugins_manifest
import cron.jobs, gateway.config, tools.toolsets, tools.builtin.files.extract
import approval.threat_patterns
print(json.dumps(sorted(
    {name.split(".")[0] for name, module in sys.modules.items()
     if (getattr(module, "__file__", None) or "").startswith(sys.argv[1])}
)))
"""


def test_every_package_the_control_plane_loads_is_copied(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "HERMES_HOME": str(tmp_path), "NOVA_HOME": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-c", _LOAD, f"{ROOT}{os.sep}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    loaded = {name for name in json.loads(done.stdout.splitlines()[-1]) if (ROOT / name).is_dir()}

    copied = set(re.findall(r"^COPY (\w+)/ /opt/nova/\1/$", DOCKERFILE.read_text(), re.MULTILINE))
    assert loaded - copied == set()


def test_the_images_dependencies_match_the_projects_pins():
    project = (ROOT / "pyproject.toml").read_text().lower()
    line = next(row for row in DOCKERFILE.read_text().splitlines() if "pip install" in row)
    pins = re.findall(r'"([\w.]+==[\w.]+)"', line)
    assert {pin.split("==")[0].lower() for pin in pins} == {"pyyaml", "ruamel.yaml", "croniter"}
    for pin in pins:
        assert f'"{pin.lower()};' in project
