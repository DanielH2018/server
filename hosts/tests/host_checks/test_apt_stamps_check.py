"""Every host reports when Ubuntu's own update job stops working, by the age of its two stamps.

`apt.systemd.daily` ends as a success when the package lock is taken or a step fails, so its
unit never fails. `apt-stamps-check.sh.j2` in the unattended-upgrades component reads the stamps
it touches only after a good run. The job also waits for a running homelab-updater, the one
known holder of that lock.

Run: uv run pytest hosts/tests/host_checks/test_apt_stamps_check.py
"""

import os
import re

import pytest

from _host_packages import installed_check_list
from _helpers import REPO
from _host_packages import HOSTS, shipped_text
from _shell_render import rendered_shell_text
from lib.proc_testing import run, write_exec

SCRIPT = rendered_shell_text(
    "components", "unattended-upgrades", "apt-stamps-check.sh.j2"
)
CHECK_LIB = REPO / "hosts" / "components" / "check-lib" / "files"
NOW = 1_800_000_000
DAY = 86400


def _run(tmp_path, **age_days: float):
    """Run the check over stamps of these ages, `update` and `upgrade`; one left out is missing."""
    stamps = tmp_path / "periodic"
    stamps.mkdir()
    for name, days in age_days.items():
        path = stamps / f"{name}-stamp"
        path.touch()
        os.utime(path, (NOW - days * DAY, NOW - days * DAY))
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    result = run(
        [
            str(
                write_exec(
                    tmp_path / "check.sh", SCRIPT.replace("$(date +%s)", str(NOW))
                )
            )
        ],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB),
            "TEXTFILE_DIR": str(textfile),
            "CHECK_LIST": installed_check_list(tmp_path),
            "STAMP_DIR": str(stamps),
        },
    )
    prom = (textfile / "apt-stamps.prom").read_text()
    [success] = re.findall(
        r'^homelab_check_success\{check="apt-stamps"\} (\d)$', prom, re.M
    )
    return result.returncode, result.stdout, success


def test_two_young_stamps_pass(tmp_path):
    assert _run(tmp_path, update=2.9, upgrade=2.9) == (0, "", "1")


@pytest.mark.parametrize(
    ("ages", "named"),
    [
        ({"update": 4, "upgrade": 1}, "update-stamp is 4 days old"),
        ({"update": 1, "upgrade": 4}, "upgrade-stamp is 4 days old"),
        ({"update": 1}, "upgrade-stamp is missing"),
    ],
)
def test_an_old_or_missing_stamp_fails_and_is_named(tmp_path, ages, named):
    code, out, success = _run(tmp_path, **ages)
    assert (code, success) == (0, "0")
    assert out.startswith(named) and out.count("\n") == 1


def test_the_upgrade_limit_outlasts_each_hosts_own_schedule():
    """daniel-pi0 upgrades on Saturdays alone, so a 3-day limit there would fail every week."""
    limits = {
        host: int(
            re.findall(
                r"^UPGRADE_MAX_DAYS=(\d+)$",
                shipped_text(host, "/usr/lib/homelab/apt-stamps-check"),
                re.M,
            )[0]
        )
        for host in HOSTS
    }
    assert limits == {host: 9 if host == "daniel-pi0" else 3 for host in HOSTS}


@pytest.mark.parametrize("unit", ["apt-daily", "apt-daily-upgrade"])
def test_ubuntus_job_waits_for_a_running_updater(unit):
    path = f"/usr/lib/systemd/system/{unit}.service.d/60-homelab-after-updater.conf"
    for host in HOSTS:
        assert "\nAfter=homelab-updater.service\n" in shipped_text(host, path), host
