"""The rendered `crowdsec-probe` component: crowdsec's edge probe timer in the Pi package.

These tests hold the script and unit paths, the timer's enable link and the user that owns
`/var/log/pi-health/`. The script's behaviour is run against a stub `curl` in
`tests/services/crowdsec/test_crowdsec_edge_probe_contract.py`.

Run: uv run pytest hosts/lib/tests/components/test_crowdsec_probe_component.py
"""

import re

import _host_packages
import pytest

from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/crowdsec-edge-probe"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def test_the_component_ships_the_script_and_links_the_timer(package):
    assert package.files[SCRIPT][1] == 0o755
    assert {
        f"{UNITS}/homelab-crowdsec-probe.{kind}" for kind in ("service", "timer")
    } <= set(package.files)
    assert "homelab-crowdsec-probe.timer" in package.enable_links()


def test_the_probe_unit_names_its_user_beside_the_logs_directory(package):
    """Without `User=`, systemd hands /var/log/pi-health to root at each start."""
    unit = _text(package, f"{UNITS}/homelab-crowdsec-probe.service")
    assert "LogsDirectory=pi-health\n" in unit
    assert re.findall(r"^User=(\S+)$", unit, re.MULTILINE)
