"""The `k3s-restart` component as daniel-box's package renders it: the unit, the timer, the files."""

import re

import pytest

from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

SYSTEM = "/usr/lib/systemd/system/"
SERVICE = f"{SYSTEM}homelab-k3s-restart.service"


@pytest.fixture(scope="module")
def package():
    return host_mode.render_host("daniel-box")


def text(package, dst: str) -> str:
    return package.files[dst][0].decode()


def test_the_service_loads_the_credential_in_h4s_form_after_the_secrets_unit(package):
    unit = text(package, SERVICE)
    assert "LoadCredential=k3s_readonly_token:/run/credstore/k3s_readonly_token" in unit
    assert "Wants=homelab-secrets.service" in unit
    assert "After=homelab-secrets.service" in unit
    assert "k3s_readonly_token" in package.credentials
    # A restart killed at the timeout is recorded as failed at once.
    assert re.search(r"^ExecStopPost=.* --stop-post ", unit, re.M)
    # homelab-k3s-restart imports k3s_gates, and aide-check pages on a cache file beside it.
    assert "Environment=PYTHONDONTWRITEBYTECODE=1" in unit.splitlines()


def test_the_timer_is_enabled_from_timers_target(package):
    link = f"{SYSTEM}timers.target.wants/homelab-k3s-restart.timer"
    # The UPS watchdog timer is a second enable link, so only this one is held.
    assert package.links[link] == "../homelab-k3s-restart.timer"


def test_the_package_ships_the_script_and_the_gates_side_by_side(package):
    for name in ("homelab-k3s-restart", "k3s_gates.py"):
        body, mode = package.files[f"/usr/lib/homelab/{name}"]
        assert body == (REPO / "hosts/lib" / name).read_bytes()
        assert mode == 0o755


def test_daniel_box_arms_the_updater_timer(package):
    # Without the link, every daniel-box package change waits for a hand start.
    link = f"{SYSTEM}timers.target.wants/homelab-updater.timer"
    assert package.links[link] == "../homelab-updater.timer"
