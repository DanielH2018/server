"""The rendered `pi-heartbeats` component: the Pi's heartbeats as packaged timers.

The scripts' own behaviour is run against stubs in `hosts/tests/pi/test_pi_*.py`. These tests hold the
units that run the scripts, and the journal warnings' path into the log forwarder.

Run: uv run pytest hosts/lib/tests/components/test_pi_heartbeats_component.py
"""

import fnmatch
import re

import _host_packages
import pytest

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
LIB = "/usr/lib/homelab"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def test_the_component_ships_its_units_and_links_its_timers(package):
    names = ("sd-health", "gz-integrity", "watchdog-health", "audit-health")
    units = {
        f"homelab-pi-{name}.{kind}" for name in names for kind in ("service", "timer")
    }
    assert units <= set(package.units())
    assert set(package.enable_links()) >= {f"homelab-pi-{name}.timer" for name in names}


def test_each_service_runs_its_script_as_sys_user(package):
    user = render_context(None, "daniel-pi0", inventory=REPO_INVENTORY)["sys_user"]
    for service, script in (
        ("homelab-pi-sd-health.service", "pi-sd-health"),
        ("homelab-pi-gz-integrity.service", "pi-gz-integrity"),
        ("homelab-pi-watchdog-health.service", "pi-watchdog-health"),
        ("homelab-pi-audit-health.service", "pi-audit-health"),
    ):
        unit = _text(package, f"{UNITS}/{service}")
        assert f"User={user}\n" in unit, service
        assert f"ExecStart={LIB}/{script}\n" in unit, service
        assert "LogsDirectory=pi-health\n" in unit, service
        assert package.files[f"{LIB}/{script}"][1] == 0o755


def test_the_logrotate_file_ships_at_optimize_pis_path(package):
    text, mode = package.files["/etc/logrotate.d/pi-health"]
    assert mode == 0o644
    assert b"/var/log/pi-health/*.log {" in text
    assert b"create 0644" in text and b"copytruncate" not in text.split(b"{", 1)[1]


def _directives(unit: str) -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in unit.splitlines()
        if "=" in line and not line.startswith("#")
    )


def test_the_journal_warnings_land_in_a_file_the_log_forwarder_ships(package):
    unit = _directives(_text(package, f"{UNITS}/homelab-pi-journal-warnings.service"))
    argv = unit["ExecStart"].split()
    assert argv[0] == "/usr/bin/journalctl"
    assert {"-b", "-o", "short-iso"} <= set(argv)
    assert argv[argv.index("-p") + 1] == "warning"
    runtime = unit["RuntimeDirectory"]
    assert f"--cursor-file=/run/{runtime}/cursor" in argv
    assert unit["RuntimeDirectoryPreserve"] == "yes"

    target = unit["StandardOutput"].removeprefix("append:")
    config = _text(package, "/usr/lib/homelab/homelab-log-forwarder.conf")
    glob = re.search(r'type="imfile" file="(/var/log/[^"]+)"', config)
    assert glob and fnmatch.fnmatch(target, glob[1]), target


def test_the_journal_warnings_unit_fails_when_the_system_journal_is_unreadable(package):
    # journalctl -q falls back to the user's own journal and exits 0, so only a pre-check opening
    # the system journal fails the unit.
    unit = _directives(_text(package, f"{UNITS}/homelab-pi-journal-warnings.service"))
    assert unit["ExecStartPre"].split() == [
        "/usr/bin/head",
        "-c0",
        "/var/log/journal/%m/system.journal",
    ]


def test_the_journal_warnings_unit_runs_its_heartbeat_after_each_copy(package):
    unit = _directives(_text(package, f"{UNITS}/homelab-pi-journal-warnings.service"))
    script = unit["ExecStartPost"]
    assert script == f"{LIB}/pi-journal-warnings-health"
    assert package.files[script][1] == 0o755
