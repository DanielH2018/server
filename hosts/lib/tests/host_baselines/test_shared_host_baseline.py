"""The baseline every host package ships, checked once per host.

The `initial_setup` components are host-neutral, so each rule here runs on daniel-pi0,
daniel-box and daniel-server, and a broken rule fails one row per host. What only one host
ships stays in that host's module: `test_pi_*`, `test_box_*` and `test_server_*`.

Run: uv run pytest hosts/lib/tests/host_baselines/test_shared_host_baseline.py
"""

import datetime as dt
import json
import re

import _host_packages
from _host_packages import text
import pytest
from test_pi_firewall_and_maintenance import _reboot, slot_check, slot_of

from lib.estate import REPO_INVENTORY
from lib.proc_testing import fake_bin, run
from lib.render_context import render_context
from lib.repo_paths import REPO
from reconcile_lib.lines import with_line
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.host_manifest import MANIFEST

HOSTS = ("daniel-pi0", "daniel-pi5", "daniel-box", "daniel-server")
CLUSTER_HOSTS = {"daniel-box", "daniel-server"}
SSHD_D = "/etc/ssh/sshd_config.d"
APT_LOCAL = "/etc/apt/apt.conf.d/52unattended-upgrades-local"
JOURNALD = "/etc/systemd/journald.conf.d/50-homelab.conf"
UNITS = "/usr/lib/systemd/system"
# fwupd runs only on daniel-box. The Pi's AIDE scan outgrew its memory
# and reset the board, so it has none.
TIMER_HOSTS = {
    "homelab-apt-autoremove.timer": set(HOSTS),
    "homelab-reboot.timer": set(HOSTS),
    "homelab-rkhunter-check.timer": set(HOSTS),
    "homelab-aide-check.timer": CLUSTER_HOSTS,
    "homelab-firmware-update.timer": {"daniel-box"},
}
# Whether each host's main sshd_config sets PermitRootLogin, as rkhunter.conf.local reads it.
ALLOW_SSH_ROOT_USER = {
    "daniel-pi0": "unset",
    "daniel-pi5": "unset",
    "daniel-box": "no",
    "daniel-server": "no",
}
# The jobs besides the reboot that a clock correction must not start, and a host of each.
SLOT_CHECKED = {
    "homelab-apt-autoremove": "daniel-pi0",
    "homelab-firmware-update": "daniel-box",
    "homelab-kernel-upgrade": "daniel-pi0",
}
HOMELAB_TOOLS = ("uv", "vale", "flux", "dyff")


@pytest.fixture(scope="module", params=HOSTS)
def hostname(request) -> str:
    return request.param


@pytest.fixture(scope="module")
def package(hostname) -> host_mode.Package:
    return _host_packages.package(hostname)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files[MANIFEST][0])


@pytest.fixture(scope="module")
def context(hostname) -> dict:
    return render_context(None, hostname, inventory=REPO_INVENTORY)


def test_the_hosts_are_every_host_with_a_package():
    packaged = {path.parent.name for path in (REPO / "hosts").glob("*/package.yml")}
    assert packaged == set(HOSTS)


def test_sshd_sysctl_and_journald_activate_on_change(package):
    assert package.activations[f"{SSHD_D}/10-homelab.conf"] == "reload:ssh.service"
    assert (
        package.activations[f"{SSHD_D}/90-homelab-match.conf"] == "reload:ssh.service"
    )
    assert package.activations["/etc/sysctl.d/90-homelab-host-tuning.conf"] == "sysctl"
    assert package.activations[JOURNALD] == "try-restart:systemd-journald.service"


def test_the_apt_file_appends_every_origin_pattern_including_github_cli(
    package, context
):
    patterns = context["unattended_upgrades_origins_patterns"]
    assert "origin=gh,codename=stable" in patterns
    # The `::` form appends, so a `{ ... }` block or Allowed-Origins here would drop -security.
    appended = re.findall(
        r'^Unattended-Upgrade::Origins-Pattern:: "(.*)";$',
        text(package, APT_LOCAL),
        re.M,
    )
    assert appended == patterns


@pytest.mark.parametrize("timer", sorted(TIMER_HOSTS))
def test_each_maintenance_timer_ships_only_where_its_job_runs(
    hostname, package, manifest, timer
):
    expected = hostname in TIMER_HOSTS[timer]
    assert (timer in manifest["enable_links"]) == expected
    assert (f"{UNITS}/{timer}" in package.files) == expected


def test_the_scans_source_the_check_library_and_load_no_credential(hostname, package):
    scans = [
        scan
        for scan in ("rkhunter", "aide")
        if hostname in TIMER_HOSTS[f"homelab-{scan}-check.timer"]
    ]
    for scan in scans:
        script = text(package, f"/usr/lib/homelab/{scan}-check")
        assert "source /usr/lib/homelab/homelab-check-lib.sh ||" in script
        assert "CREDENTIALS_DIRECTORY" not in script
        unit = text(package, f"{UNITS}/homelab-{scan}-check.service")
        assert "LoadCredential" not in unit and "homelab-secrets" not in unit
    assert "healthchecks_ping_key" in package.credentials
    root = ALLOW_SSH_ROOT_USER[hostname]
    assert f"\nALLOW_SSH_ROOT_USER={root}\n" in text(
        package, "/etc/rkhunter.conf.local"
    )


def test_the_weekly_reboot_pings_this_hosts_check(hostname, package, tmp_path, context):
    result, calls = _reboot(package, tmp_path)

    assert result.returncode == 0, result.stderr
    delay = context["weekly_reboot_shutdown_delay_minutes"]
    assert calls == [
        f"shutdown -r +{delay}",
        "curl -fs -m 10 --retry 5 --retry-delay 10 --retry-all-errors "
        f"https://hc-ping.com/fixture-key/weekly-reboot-{hostname}",
    ]


def test_a_reboot_shutdown_refuses_fails_and_sends_no_ping(package, tmp_path):
    result, calls = _reboot(package, tmp_path, shutdown="exit 1\n")
    assert (result.returncode, calls) == (1, [])


def test_a_failed_ping_does_not_fail_a_reboot_that_is_scheduled(package, tmp_path):
    result, calls = _reboot(package, tmp_path, curl="exit 6\n")
    assert result.returncode == 0, result.stderr
    [scheduled] = calls
    assert scheduled.startswith("shutdown -r +")


@pytest.mark.parametrize(
    ("offset", "runs"),
    [
        pytest.param(dt.timedelta(seconds=-1), False, id="just-before"),
        pytest.param(dt.timedelta(minutes=15, seconds=59), True, id="latest-start"),
        pytest.param(dt.timedelta(minutes=16), False, id="too-late"),
        pytest.param(dt.timedelta(days=-1), False, id="right-time-wrong-day"),
        pytest.param(dt.timedelta(hours=12), False, id="right-day-wrong-time"),
    ],
)
def test_the_weekly_reboot_runs_only_inside_its_slot(package, tmp_path, offset, runs):
    """A correction of the clock after a power loss starts the timer at any time."""
    at = slot_of(package, "homelab-reboot.timer") + offset

    result, calls = _reboot(package, tmp_path, at=at)

    assert result.returncode == 0, result.stdout
    assert [call.split()[0] for call in calls] == (["shutdown", "curl"] if runs else [])


def test_the_weekly_reboot_trusts_no_clock_ntp_has_not_synchronized(package, tmp_path):
    """The clock can read a Sunday of months ago, inside the slot, until NTP corrects it."""
    old_sunday = slot_of(package, "homelab-reboot.timer") - dt.timedelta(weeks=14)

    result, calls = _reboot(package, tmp_path, at=old_sunday, synchronized=False)

    assert result.returncode == 0, result.stdout
    assert calls == []


def test_a_failed_validation_does_not_fail_a_run_outside_the_slot(package, tmp_path):
    late = slot_of(package, "homelab-reboot.timer") + dt.timedelta(hours=12)

    result, calls = _reboot(package, tmp_path, at=late, validate_failed=True)

    assert result.returncode == 0, result.stdout
    assert calls == []


def test_a_clock_that_cannot_be_read_fails_the_weekly_reboot(package, tmp_path):
    """A skip would look like the expected end, so the unit must fail."""
    result, calls = _reboot(package, tmp_path, timedatectl="exit 1\n")

    assert result.returncode == 1, result.stdout
    assert calls == []


@pytest.mark.parametrize("job", sorted(SLOT_CHECKED))
def test_a_clock_correction_starts_no_firmware_or_kernel_write(job, tmp_path):
    """The timer's start is refused outside the slot; a hand start names no timer and runs."""
    package = _host_packages.package(SLOT_CHECKED[job])
    timer = f"{job}.timer"
    unit = text(package, f"{UNITS}/{job}.service")
    assert "\nExecCondition=/usr/lib/homelab/timer_slot.py $TRIGGER_UNIT\n" in unit
    slot = slot_of(package, timer)

    def check(at: dt.datetime, *argv: str) -> int:
        lib_dir, queries = slot_check(package, tmp_path / f"{at:%H%M}", timer, at)
        stubs = fake_bin(tmp_path / f"{at:%H%M}" / "bin", **queries)
        return run([str(lib_dir / "timer_slot.py"), *argv], stub_bin=stubs).returncode

    late = slot + dt.timedelta(hours=1)
    assert check(slot, timer) == 0
    assert check(late, timer) == 3
    assert check(late) == 0


@pytest.mark.parametrize(
    "unit", ["apport.service", "fwupd-refresh.timer", "lxd-installer.socket"]
)
def test_every_host_holds_an_unwanted_unit_stopped_by_a_false_condition(
    package, manifest, unit
):
    dropin = text(package, f"{UNITS}/{unit}.d/50-homelab.conf")
    assert dropin.endswith("ConditionPathExists=!/\n")
    # No policy, so reconcile restarts the unit when the drop-in lands: the stop runs without a
    # reboot and the condition skips the start.
    assert manifest["units"][unit] == {}


def test_every_host_switches_cloud_init_off_after_its_first_start(package):
    assert "/etc/cloud/cloud-init.disabled" in package.files


@pytest.mark.parametrize(
    ("path", "stock", "edited"),
    [
        pytest.param(
            "/etc/pam.d/sshd",
            "session    optional     pam_motd.so  motd=/run/motd.dynamic\n"
            "session    optional     pam_motd.so noupdate\n",
            "#session    optional     pam_motd.so  motd=/run/motd.dynamic\n"
            "session    optional     pam_motd.so noupdate\n",
            id="welcome-text",
        ),
        pytest.param(
            "/etc/default/motd-news",
            'ENABLED=1\nURLS="https://motd.ubuntu.com"\n',
            'ENABLED=0\nURLS="https://motd.ubuntu.com"\n',
            id="news-fetch",
        ),
    ],
)
def test_every_host_edits_the_stock_line_that_switches_it_off(
    package, path, stock, edited
):
    [edit] = [e for e in package.lines if e["path"] == path]
    assert with_line(stock, edit) == edited


def test_every_host_lets_who_read_the_name_service_files(package):
    who = "/etc/apparmor.d/local/who"
    assert text(package, who) == "include <abstractions/nameservice>\n"
    assert package.activations[who] == "reload:apparmor.service"


@pytest.mark.parametrize("tool", HOMELAB_TOOLS)
def test_the_cluster_hosts_put_each_homelab_tool_on_path(hostname, package, tool):
    if hostname not in CLUSTER_HOSTS:
        assert f"/usr/bin/{tool}" not in package.files
        return
    body, mode = package.files[f"/usr/bin/{tool}"]
    assert mode == 0o755
    assert f'exec /usr/lib/homelab/bin/{tool} "$@"' in body.decode()
    assert "homelab-tools" in package.depends


def test_every_host_keeps_the_unused_network_modules_from_loading(package):
    conf = package.files["/etc/modprobe.d/50-homelab-rare-network.conf"][0].decode()
    installs = [line for line in conf.splitlines() if not line.startswith("#")]
    assert installs == [f"install {name} /bin/true" for name in ("sctp", "rds", "tipc")]


# A file of our own in one of these directories does what an edit to the distribution's would.
DROPIN_DIRS = {
    "/etc/modprobe.d",
    "/etc/modules-load.d",
    "/etc/security/limits.d",
    "/etc/sudoers.d",
    "/etc/sysctl.d",
}


def test_no_line_edit_targets_a_file_in_a_directory_that_takes_our_own(package):
    assert not [
        e["path"] for e in package.lines if e["path"].rsplit("/", 1)[0] in DROPIN_DIRS
    ]
