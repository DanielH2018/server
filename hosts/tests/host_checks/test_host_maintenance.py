"""The weekly host-maintenance crons write a textfile verdict their rules read.

The apt autoremove, dpkg purge and firmware update crons run through
`files/host-maintenance.sh`, and two properties hold:

THE VERDICT IS THE JOB'S OWN EXIT CODE. fwupdmgr exits 2 when there is nothing to update, the
normal weekly case, so 2 is a success there and nowhere else. A failed purge inside the dpkg
pipeline reaches the verdict through pipefail.

EACH CRON NAMES THE CHECK ITS RULES READ, on exactly the hosts that run it.

`test_rule_deadline_literals.py` holds each rule's literals to the script's DEADLINE_S.

Run: uv run pytest hosts/tests/host_checks/test_host_maintenance.py
"""

import os
import re

import pytest
from _helpers import REPO
from _host_packages import package, shipped_text
from lib.estate import shared_vars
from lib.proc_testing import fake_bin, run, write_exec
from test_aide_check import _textfile

SCRIPT = (
    REPO / "hosts" / "components" / "host-maintenance" / "files" / "host-maintenance.sh"
)
CHECK_LIB = (
    REPO / "hosts" / "components" / "check-lib" / "files" / "homelab-check-lib.sh"
)

EVERY_HOST = {"daniel-box", "daniel-server", "daniel-pi"}
# daniel-box is the one host with fwupd, so it alone ships the firmware-update unit.
JOBS = {
    "apt-autoremove": ("Weekly apt autoremove", "AptAutoremove", EVERY_HOST),
    "dpkg-purge": ("Weekly dpkg purge orphaned configs", "DpkgPurge", EVERY_HOST),
    "firmware-update": ("Weekly firmware update", "FirmwareUpdate", {"daniel-box"}),
}

# `dpkg -l` lists one removed package with its config left behind; `--purge` exits $PURGE_RC.
DPKG_STUB = """\
if [ "$1" = "-l" ]; then
  echo "rc  oldpkg  1.0  amd64  removed package"
  exit 0
fi
echo "purging $*"
exit "${PURGE_RC:-0}"
"""


def _run(tmp_path, job: str, rc: int, *, writable: bool = True):
    """Run host-maintenance.sh JOB with its command stubbed to exit `rc`.

    `writable=False` leaves the textfile directory missing. Returns (exit code, stdout).
    """
    script = write_exec(tmp_path / "host-maintenance.sh", SCRIPT.read_text())
    textfile = tmp_path / "textfile"
    if writable:
        textfile.mkdir()
    stubs = fake_bin(
        tmp_path / "bin",
        **{"apt-get": f"exit {rc}\n"},
        fwupdmgr=f'[ "$1" = refresh ] && exit 0\nexit {rc}\n',
        dpkg=DPKG_STUB,
    )
    result = run(
        [str(script), job],
        env={
            **os.environ,
            "HOMELAB_LIB_DIR": str(CHECK_LIB.parent),
            "TEXTFILE_DIR": str(textfile),
            "PURGE_RC": str(rc),
        },
        stub_bin=stubs,
    )
    return result.returncode, result.stdout


def deadline() -> int:
    [found] = re.findall(r"^DEADLINE_S=(\d+)$", SCRIPT.read_text(), re.M)
    return int(found)


@pytest.mark.parametrize(
    ("job", "rc", "success"),
    [
        ("firmware-update", 2, "1"),
        ("firmware-update", 0, "1"),
        ("firmware-update", 1, "0"),
        ("apt-autoremove", 0, "1"),
        ("apt-autoremove", 2, "0"),
        ("dpkg-purge", 0, "1"),
        ("dpkg-purge", 1, "0"),
    ],
)
def test_the_verdict_follows_the_jobs_exit_code(tmp_path, job, rc, success):
    """A failed job exits 0, so the unit's failed state is left to say no verdict was written."""
    code, out = _run(tmp_path, job, rc)
    series = _textfile(tmp_path, job)
    assert series["homelab_check_success"] == success
    assert series["homelab_check_deadline_seconds"] == str(deadline())
    assert code == 0
    assert (f"{job} failed: exit" in out) == (success == "0")


@pytest.mark.parametrize("rc", [0, 1])
def test_a_verdict_that_cannot_be_written_fails_the_run(tmp_path, rc):
    code, _ = _run(tmp_path, "apt-autoremove", rc, writable=False)
    assert code == 1


def test_each_unit_runs_the_wrapper_with_the_check_its_rules_read():
    for check, (_, _, hosts) in JOBS.items():
        unit = f"/usr/lib/systemd/system/homelab-{check}.service"
        for host in EVERY_HOST:
            shipped = unit in package(host).files
            assert shipped == (host in hosts), (
                f"{host} {'ships' if shipped else 'lacks'} {unit}, but its rules "
                f"{'do not read' if shipped else 'read'} {check}"
            )
            if shipped:
                assert f"\nExecStart=/usr/lib/homelab/host-maintenance {check}\n" in (
                    shipped_text(host, unit)
                ), f"{host}'s {unit} does not run the wrapper with {check}"


@pytest.mark.parametrize(
    ("unit", "hosts"),
    [("homelab-reboot", EVERY_HOST), ("homelab-docker-prune", {"daniel-pi"})],
)
def test_a_missing_ping_key_skips_only_the_ping(unit, hosts):
    """LoadCredential= fails the unit on a missing key file (243/CREDENTIALS); Import does not."""
    path = f"/usr/lib/systemd/system/{unit}.service"
    for host in hosts:
        text = shipped_text(host, path)
        assert "\nImportCredential=healthchecks_ping_key\n" in text, f"{host} {path}"
        assert "LoadCredential=" not in text, f"{host} {path}"


@pytest.mark.parametrize("host", sorted(EVERY_HOST))
def test_the_reboot_fires_at_the_slot_the_mute_derives_from(host):
    """Alertmanager's `weekly-reboot` mute reads the same `weekly_reboot_*` values."""
    values = shared_vars()
    day = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")[
        values["weekly_reboot_weekday"]
    ]
    at = f"{values['weekly_reboot_hour']:02d}:{values['weekly_reboot_minute']:02d}"
    timer = shipped_text(host, "/usr/lib/systemd/system/homelab-reboot.timer")
    assert f"OnCalendar={day} *-*-* {at}:00 {values['weekly_reboot_timezone']}" in timer
    script = shipped_text(host, "/usr/lib/homelab/homelab-reboot")
    assert f"shutdown -r +{values['weekly_reboot_shutdown_delay_minutes']}" in script


@pytest.mark.parametrize(
    ("prune_rc", "suffix", "exit_code"), [(0, "", 0), (1, "/fail", 1)]
)
def test_the_prune_pings_the_check_for_its_outcome(
    tmp_path, prune_rc, suffix, exit_code
):
    script = write_exec(
        tmp_path / "docker-prune",
        shipped_text("daniel-pi", "/usr/lib/homelab/docker-prune"),
    )
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "healthchecks_ping_key").write_text("KEY")
    pings = tmp_path / "pings"
    stubs = fake_bin(
        tmp_path / "bin",
        docker=f"exit {prune_rc}\n",
        curl=f'echo "$@" >> {pings}\n',
    )
    result = run(
        [str(script)],
        env={**os.environ, "CREDENTIALS_DIRECTORY": str(creds)},
        stub_bin=stubs,
    )
    assert result.returncode == exit_code
    assert pings.read_text().strip().endswith(f"/KEY/daniel-pi-docker-prune{suffix}")
