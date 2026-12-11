"""slskd's liveness probe restarts it when its Soulseek server connection hangs in Disconnecting.

The probe runs inside the slskd image with `sh` and `wget`. These tests run the rendered
command under `sh` with a stub `wget` that prints a recorded `/api/v0/server` response.
"""

import pytest

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import fake_bin, run

# Recorded from the live pod 17 hours into the hang.
_HUNG = (
    '{"address":"vps.slsknet.org","ipEndPoint":"208.76.170.59:2271","state":"Disconnecting",'
    '"isConnected":false,"isConnecting":false,"isLoggedIn":false,"isLoggingIn":false,'
    '"isTransitioning":true}'
)
_LOGGED_IN = (
    '{"address":"vps.slsknet.org","ipEndPoint":"208.76.170.59:2271","state":"Connected, LoggedIn",'
    '"isConnected":true,"isConnecting":false,"isLoggedIn":true,"isLoggingIn":false,'
    '"isTransitioning":false}'
)
_RECONNECT_BACKOFF = (
    '{"address":"vps.slsknet.org","ipEndPoint":null,"state":"Disconnected",'
    '"isConnected":false,"isConnecting":false,"isLoggedIn":false,"isLoggingIn":false,'
    '"isTransitioning":false}'
)


def _liveness_command() -> list[str]:
    deployments: list[dict] = [
        as_object(d, "slskd deployment.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("slskd", "deployment.yaml")
        )
        if d
    ]
    [deployment] = deployments
    [slskd] = [
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == "slskd"
    ]
    return slskd["livenessProbe"]["exec"]["command"]


def _run_probe(tmp_path, *, body: str | None) -> int:
    if body is None:
        stub = "exit 4\n"
    else:
        (tmp_path / "body.json").write_text(body)
        stub = f"cat '{tmp_path / 'body.json'}'\n"
    stub_bin = fake_bin(tmp_path / "bin", wget=stub)
    return run(_liveness_command(), stub_bin=stub_bin).returncode


def test_a_connection_hung_in_disconnecting_fails_the_probe(tmp_path):
    assert _run_probe(tmp_path, body=_HUNG) != 0


@pytest.mark.parametrize(
    "body", [_LOGGED_IN, _RECONNECT_BACKOFF], ids=["logged-in", "reconnect-backoff"]
)
def test_a_logged_in_or_reconnecting_slskd_passes_the_probe(tmp_path, body):
    assert _run_probe(tmp_path, body=body) == 0


def test_an_unanswered_api_fails_the_probe(tmp_path):
    assert _run_probe(tmp_path, body=None) != 0
