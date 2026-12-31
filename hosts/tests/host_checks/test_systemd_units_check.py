"""Every host counts its failed system units in a textfile verdict its rules read (#8219).

node-exporter runs without --collector.systemd, so a unit with no OnFailure= hook and no
textfile verdict of its own failed with nothing watching it. `systemd-units-check.sh` in the
host-maintenance component covers every unit at once.

THE VERDICT IS THE COUNT. No failed unit writes success 1; any failed unit, or a systemctl that
cannot list them, writes 0. Only the second fails the check's own unit, so the checker never
lists itself beside the unit it found.

Run: uv run pytest hosts/tests/host_checks/test_systemd_units_check.py
"""

import re

import pytest
from _host_packages import listed_deadline
from _host_check_run import run_host_check
from _host_packages import HOSTS, package
from _shell_render import rendered_shell_text

SCRIPT = rendered_shell_text(
    "components", "host-maintenance", "systemd-units-check.sh.j2"
)
TIMER = "/usr/lib/systemd/system/homelab-systemd-units.timer"

TWO_FAILED = """\
homelab-claude-pipeline-timeline.service loaded failed failed Claude pipeline timeline
nut-monitor.service                      loaded failed failed Network UPS Tools monitor
"""


def _run(tmp_path, listed: str, rc: int = 0) -> tuple[int, str, dict[str, str]]:
    """Run the check with `systemctl list-units` printing `listed` and exiting `rc`.

    The stub's `show` verb prints nothing, so the check starts no unit again.
    """
    (tmp_path / "listed").write_text(listed)
    (tmp_path / "state").mkdir(exist_ok=True)
    systemctl = (
        f'if [ "$1" = show ]; then exit 0; fi\ncat "{tmp_path / "listed"}"\nexit {rc}\n'
    )
    return run_host_check(
        tmp_path,
        SCRIPT,
        "systemd-units",
        {"systemctl": systemctl},
        STATE_DIRECTORY=str(tmp_path / "state"),
    )


def test_no_failed_unit_writes_success_1(tmp_path):
    code, _, series = _run(tmp_path, "")
    assert (code, series["homelab_check_success"]) == (0, "1")
    assert series["homelab_systemd_failed_units"] == "0"
    assert series["homelab_check_deadline_seconds"] == listed_deadline("systemd-units")
    # A series with an empty unit name would page SystemdUnitsFailed for no unit.
    assert _unit_series(tmp_path) == []


def test_a_failed_unit_writes_success_0_with_the_count(tmp_path):
    code, out, series = _run(tmp_path, TWO_FAILED)
    assert (code, series["homelab_check_success"]) == (0, "0")
    assert series["homelab_systemd_failed_units"] == "2"
    assert "homelab-claude-pipeline-timeline.service nut-monitor.service" in out


def _unit_series(tmp_path) -> list[str]:
    prom = (tmp_path / "textfile" / "systemd-units.prom").read_text()
    return re.findall(r"^homelab_systemd_unit_failed\{.*\} 1$", prom, re.M)


def test_each_failed_unit_writes_a_series_naming_it(tmp_path):
    _run(tmp_path, TWO_FAILED)
    assert _unit_series(tmp_path) == [
        'homelab_systemd_unit_failed{check="systemd-units",unit="homelab-claude-pipeline-timeline.service"} 1',
        'homelab_systemd_unit_failed{check="systemd-units",unit="nut-monitor.service"} 1',
    ]


def test_a_unit_name_with_a_systemd_escape_is_escaped_for_the_text_format(tmp_path):
    _run(
        tmp_path,
        "systemd-fsck@dev-disk-by\\x2duuid-1.service loaded failed failed fsck\n",
    )
    assert _unit_series(tmp_path) == [
        'homelab_systemd_unit_failed{check="systemd-units",unit="systemd-fsck@dev-disk-by\\\\x2duuid-1.service"} 1'
    ]


@pytest.mark.parametrize("host", HOSTS)
def test_every_host_runs_the_check_that_reports_its_failed_units(host):
    """Most jobs name no OnFailure= hook, so this timer is how their failure reaches anyone."""
    assert TIMER in package(host).files
    assert "homelab-systemd-units.timer" in package(host).enable_links()


def test_a_systemctl_that_cannot_list_writes_success_0(tmp_path):
    code, _, series = _run(tmp_path, "Failed to connect to bus", rc=1)
    assert (code, series["homelab_check_success"]) == (0, "0")
