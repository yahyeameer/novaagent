"""An AWS role on the machine, used from a gateway that serves several profiles."""

from __future__ import annotations

import subprocess
import sys

import pytest

from agent import bedrock_adapter


@pytest.fixture
def multiplexed(monkeypatch):
    monkeypatch.setattr("hermes_constants.get_hermes_home_override", lambda: "/some/profile")
    monkeypatch.setattr("agent.secret_scope.is_multiplex_active", lambda: True)
    monkeypatch.setattr("agent.secret_scope.current_secret_scope", dict)

    def configure(value):
        monkeypatch.setattr(
            "hermes_cli.config.load_config_readonly", lambda: {"bedrock": {"ambient_credentials": value}})

    return configure


def test_a_profile_that_asks_for_the_machines_role_gets_it(multiplexed):
    multiplexed(True)
    assert bedrock_adapter.scoped_aws_session_kwargs() == {}


@pytest.mark.parametrize("value", [None, False, "true", 1])
def test_anything_else_is_still_refused(multiplexed, value):
    multiplexed(value)
    with pytest.raises(RuntimeError, match="Bedrock auth is refused"):
        bedrock_adapter.scoped_aws_session_kwargs()


def test_botocore_imported_first_still_makes_a_tls_context():
    """It kept the original SSLContext and recursed on its first request."""
    pytest.importorskip("botocore")
    pytest.importorskip("truststore")
    code = (
        "import botocore.httpsession as h\n"
        "from agent.ssl_verify import install_truststore\n"
        "assert install_truststore()\n"
        "h.create_urllib3_context()\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr[-500:]
