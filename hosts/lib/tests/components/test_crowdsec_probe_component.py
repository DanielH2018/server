"""The rendered `crowdsec-probe` component: crowdsec's edge probe timer in the Pi package.

These tests hold the script and unit paths, the timer's enable link and the one `User=` every unit
writing `/var/log/pi-health/` declares. The script's behaviour is run against a stub `curl` in
`tests/services/crowdsec/test_crowdsec_edge_probe_contract.py`.

Run: uv run pytest hosts/lib/tests/components/test_crowdsec_probe_component.py
"""

import re

import _host_packages
import pytest

from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/crowdsec-edge-probe"
LOGS_DIRECTORY_UNITS = frozenset(
    f"homelab-{name}.service"
    for name in (
        "pi-sd-health",
        "pi-gz-integrity",
        "pi-watchdog-health",
        "pi-audit-health",
        "pi-journal-warnings",
        "crowdsec-probe",
    )
)


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def logs_directory_problems(units: dict[str, str]) -> list[str]:
    """Why the units declaring `LogsDirectory=pi-health` do not share one `User=`, [] when they do."""
    users = {
        name: re.findall(r"^User=(.*)$", text, re.MULTILINE)
        for name, text in units.items()
        if re.search(r"^LogsDirectory=pi-health$", text, re.MULTILINE)
    }
    problems = [
        f"{name} declares no User=" for name, found in users.items() if not found
    ]
    if len({tuple(found) for found in users.values()}) > 1:
        problems.append(f"the units name different users: {sorted(users.items())}")
    return problems


def _pi_health_units(package: host_mode.Package) -> dict[str, str]:
    return {
        dst.rsplit("/", 1)[1]: _text(package, dst)
        for dst in package.files
        if dst.startswith(UNITS) and dst.endswith(".service")
    }


def test_the_component_ships_the_script_and_links_the_timer(package):
    assert package.files[SCRIPT][1] == 0o755
    assert {
        f"{UNITS}/homelab-crowdsec-probe.{kind}" for kind in ("service", "timer")
    } <= set(package.files)
    assert "homelab-crowdsec-probe.timer" in package.enable_links()


def test_every_unit_writing_pi_health_names_the_same_user(package):
    units = _pi_health_units(package)
    declaring = {
        name for name, text in units.items() if "LogsDirectory=pi-health\n" in text
    }
    assert declaring == LOGS_DIRECTORY_UNITS
    assert logs_directory_problems(units) == []


def test_a_probe_unit_running_as_another_user_is_flagged(package):
    units = _pi_health_units(package)
    key = "homelab-crowdsec-probe.service"
    units[key] = re.sub(r"^User=.*$", "User=root", units[key], flags=re.MULTILINE)
    (problem,) = logs_directory_problems(units)
    assert problem.startswith("the units name different users")
