"""slskd's liveness probe restarts it when its Soulseek server connection hangs in Disconnecting.

The probe runs inside the slskd image with `sh` and `wget`. These tests run the rendered
command under `sh` with a stub `wget` that prints a recorded `/api/v0/server` response.
"""

import pytest

from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object
from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries
from lib.k8s_yaml import install_lookup
from lib.proc_testing import fake_bin, run
from lib.render_context import render_context
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLE = K8S_ROLES / "slskd"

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
    ctx = render_context(
        ROLE,
        overrides={"container_item": k8s_entries()["slskd"]},
        strict=True,
    )
    env = make_env([ROLE / "templates", SHARED_TPL])
    install_lookup(env, ctx)
    register_ansible_filters(env)
    deployments: list[dict] = [
        as_object(d, "slskd deployment.yaml")
        for d in yaml_fast.safe_load_all(
            env.get_template("deployment.yaml.j2").render(**ctx)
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
