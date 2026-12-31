"""The failed-unit check runs a failed job once more, and only a job that is safe to repeat.

Run: uv run pytest hosts/tests/host_checks/test_failed_job_rerun.py
"""

import os

import pytest
from _host_packages import installed_check_list
from _helpers import REPO
from _shell_render import rendered_shell_text
from lib.proc_testing import fake_bin, run, write_exec

SCRIPT = rendered_shell_text(
    "components", "host-maintenance", "systemd-units-check.sh.j2"
)
CHECK_LIB = REPO / "hosts" / "components" / "check-lib" / "files"
UBUNTU_JOB = "logrotate.service"


def _check(
    tmp_path, unit=UBUNTU_JOB, *, timer="demo.timer", hook="", marker=False
) -> list[str]:
    """Run the check with `unit` failed, and return every unit it has started so far."""
    fragment = tmp_path / "fragment"
    fragment.write_text(
        "[Service]\n" + ("X-HomelabRerun=yes\n" if marker else "Type=oneshot\n")
    )
    started = tmp_path / "started"
    started.touch()
    (tmp_path / "state").mkdir(exist_ok=True)
    stubs = fake_bin(
        tmp_path / "bin",
        systemctl=(
            'case "$1" in\n'
            f'show) printf "OnFailure={hook}\\nTriggeredBy={timer}\\nFragmentPath={fragment}\\n" ;;\n'
            f'start) echo "$3" >>"{started}" ;;\n'
            f'*) echo "{unit} loaded failed failed demo" ;;\n'
            "esac\n"
        ),
    )
    result = run(
        [str(write_exec(tmp_path / "check.sh", SCRIPT))],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB),
            "TEXTFILE_DIR": str(tmp_path),
            "CHECK_LIST": installed_check_list(tmp_path),
            "STATE_DIRECTORY": str(tmp_path / "state"),
        },
        stub_bin=stubs,
    )
    assert result.returncode == 0, result.stderr
    prom = (tmp_path / "systemd-units.prom").read_text()
    assert f'homelab_systemd_unit_failed{{check="systemd-units",unit="{unit}"}} 1' in (
        prom
    ), "the rerun hides the failure it answers"
    return started.read_text().split()


@pytest.mark.parametrize(
    "job",
    [
        pytest.param({}, id="ubuntu-timer-job"),
        pytest.param(
            {"unit": "homelab-secrets.service", "timer": "", "marker": True},
            id="marked-homelab-unit",
        ),
    ],
)
def test_a_failed_job_is_started_once_until_six_hours_pass(tmp_path, job):
    name = job.get("unit", UBUNTU_JOB)
    assert _check(tmp_path, **job) == [name]
    assert _check(tmp_path, **job) == [name]
    marker = tmp_path / "state" / "rerun" / name
    old = marker.stat().st_mtime - 6 * 3600 - 120
    os.utime(marker, (old, old))
    assert _check(tmp_path, **job) == [name, name]


@pytest.mark.parametrize(
    "job",
    [
        pytest.param({"unit": "homelab-reboot.service"}, id="unmarked-homelab-job"),
        pytest.param({"unit": "nut-monitor.service", "timer": ""}, id="daemon"),
        pytest.param(
            {"hook": "wd_keepalive.service", "marker": True}, id="has-its-own-hook"
        ),
    ],
)
def test_a_unit_that_is_not_safe_to_repeat_is_never_started(tmp_path, job):
    assert _check(tmp_path, **job) == []


def test_a_check_that_cannot_write_its_marker_starts_nothing(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "rerun").write_text("")
    assert _check(tmp_path) == []
