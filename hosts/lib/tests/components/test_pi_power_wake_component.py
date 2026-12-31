"""The rendered `pi-power-wake` component: what daniel-pi0's package installs to wake the k3s nodes.

The script's behaviour is run tick by tick in
`hosts/components/pi-power-wake/tests/test_pi_power_wake.py`.

Run: uv run pytest hosts/lib/tests/components/test_pi_power_wake_component.py
"""

import re

import _host_packages
from _host_packages import text
import pytest

from lib import yaml_fast
from lib.estate import host_vars
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from lib.systemd_timer import longest_gap_s
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/pi-power-wake"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def test_the_service_watches_both_nodes_at_their_own_addresses(package):
    unit = text(package, f"{UNITS}/homelab-pi-power-wake.service")
    [command] = re.findall(r"^ExecStart=(.*)$", unit, re.M)
    nodes = {
        f"{h}={host_vars(h)['server_ip']}" for h in ("daniel-box", "daniel-server")
    }
    assert command.split()[:2] == [SCRIPT, "watch"]
    assert set(command.split()[4:]) == nodes
    assert package.files["/usr/lib/homelab/pi-wake-packet"][1] == 0o755


def test_the_tick_counters_outlive_a_run(package):
    unit = text(package, f"{UNITS}/homelab-pi-power-wake.service")
    assert "RuntimeDirectory=pi-power-wake\nRuntimeDirectoryPreserve=yes\n" in unit


def test_one_missed_tick_does_not_reset_the_counters(package):
    """The script forgets the outage when two runs are further apart than MAX_TICK_GAP_S."""
    [gap] = re.findall(r"^MAX_TICK_GAP_S=(\d+)$", text(package, SCRIPT), re.M)
    timer = text(package, f"{UNITS}/homelab-pi-power-wake.timer")
    assert 2 * longest_gap_s(timer, []) <= int(gap)


def test_a_host_still_answers_when_the_outage_is_old_enough_to_count(package):
    """The tick at OUTAGE_MIN_S must see the host up, before the UPS shutdown starts.

    That tick can trail the power cut by the minute before the first silent tick, plus the half
    tick of slack in OUTAGE_MIN_S.
    """
    [minimum] = re.findall(r"^OUTAGE_MIN_S=(\d+)$", text(package, SCRIPT), re.M)
    nut: dict = as_object(
        yaml_fast.safe_load((K8S_ROLES / "nut/defaults/main.yml").read_text()),
        "nut defaults/main.yml",
    )
    assert int(minimum) + 60 + 30 <= nut["nut_onbatt_shutdown_delay"]
