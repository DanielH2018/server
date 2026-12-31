"""The weekly host-maintenance crons write a textfile verdict their rules read.

The apt autoremove, with its config purge, and the firmware update run through
`templates/host-maintenance.sh.j2`, and two properties hold:

THE VERDICT IS THE JOB'S OWN EXIT CODE. fwupdmgr exits 2 when there is nothing to update, the
normal weekly case, so 2 is a success there and nowhere else. Either half of the autoremove job
fails it, and a failed purge inside the dpkg pipeline reaches the verdict through pipefail.

EACH CRON NAMES THE CHECK ITS COMPONENT LISTS, on exactly the hosts that run it.

Run: uv run pytest hosts/tests/host_checks/test_host_maintenance.py
"""

import pytest
from _host_check_run import run_host_check
from _host_packages import package, shipped_text
from _setup_render import component_check
from _shell_render import rendered_shell_text
from lib.estate import shared_vars

SCRIPT = rendered_shell_text("components", "host-maintenance", "host-maintenance.sh.j2")

EVERY_HOST = {"daniel-box", "daniel-server", "daniel-pi0", "daniel-pi5"}
# daniel-box is the one host with fwupd, so it alone ships the firmware-update unit.
JOBS = {
    "apt-autoremove": ("Weekly apt autoremove", "AptAutoremove", EVERY_HOST),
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


def _run(
    tmp_path, job: str, rc: int, purge_rc: int = 0
) -> tuple[int, str, dict[str, str]]:
    """Run host-maintenance.sh JOB with its command stubbed to exit `rc`."""
    stubs = {
        "apt-get": f'echo "apt-get $*"\nexit {rc}\n',
        "fwupdmgr": f'[ "$1" = refresh ] && exit 0\nexit {rc}\n',
        "dpkg": DPKG_STUB,
    }
    return run_host_check(tmp_path, SCRIPT, job, stubs, job, PURGE_RC=str(purge_rc))


@pytest.mark.parametrize(
    ("job", "rc", "purge_rc", "success"),
    [
        ("firmware-update", 2, 0, "1"),
        ("firmware-update", 0, 0, "1"),
        ("firmware-update", 1, 0, "0"),
        ("apt-autoremove", 0, 0, "1"),
        ("apt-autoremove", 2, 0, "0"),
        ("apt-autoremove", 0, 1, "0"),
    ],
)
def test_the_verdict_follows_the_jobs_exit_code(tmp_path, job, rc, purge_rc, success):
    """A failed job exits 0, so the unit's failed state is left to say no verdict was written."""
    code, out, series = _run(tmp_path, job, rc, purge_rc)
    assert series["homelab_check_success"] == success
    deadline = component_check("host-maintenance", job)["deadline_s"]
    assert series["homelab_check_deadline_seconds"] == str(deadline)
    assert code == 0
    assert (f"{job} failed: exit" in out) == (success == "0")


@pytest.mark.parametrize(
    ("rc", "purge_rc", "named"),
    [(100, 0, "autoremove"), (0, 1, "purge")],
)
def test_the_autoremove_job_runs_both_halves_and_names_the_failed_one(
    tmp_path, rc, purge_rc, named
):
    _, out, _ = _run(tmp_path, "apt-autoremove", rc, purge_rc)
    assert "apt-get autoremove -y -q -o APT::AutoRemove::SuggestsImportant=false" in out
    assert "purging --purge oldpkg" in out
    assert f"the {named} half failed" in out
    assert out.count("half failed") == 1


def test_a_failed_firmware_refresh_is_logged_and_leaves_the_verdict(tmp_path):
    stubs = {
        "fwupdmgr": '[ "$1" = refresh ] && { echo "no network"; exit 1; }\nexit 2\n'
    }
    code, out, series = run_host_check(
        tmp_path, SCRIPT, "firmware-update", stubs, "firmware-update"
    )
    assert "the metadata refresh failed: exit 1: no network" in out
    assert series["homelab_check_success"] == "1"
    assert code == 0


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


def test_a_missing_ping_key_skips_only_the_ping():
    """LoadCredential= fails the unit on a missing key file (243/CREDENTIALS); Import does not."""
    path = "/usr/lib/systemd/system/homelab-reboot.service"
    for host in EVERY_HOST:
        text = shipped_text(host, path)
        assert "\nImportCredential=healthchecks_ping_key\n" in text, f"{host} {path}"
        assert "LoadCredential=" not in text, f"{host} {path}"


# daniel-pi5 restarts two hours later, by its own vars file.
@pytest.mark.parametrize("host", sorted(EVERY_HOST - {"daniel-pi5"}))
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
