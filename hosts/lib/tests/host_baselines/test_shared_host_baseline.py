"""The baseline every host package ships, checked once per host.

The `initial_setup` components are host-neutral, so each rule here runs on daniel-pi,
daniel-box and daniel-server, and a broken rule fails one row per host. What only one host
ships stays in that host's module: `test_pi_*`, `test_box_*` and `test_server_*`.

Run: uv run pytest hosts/lib/tests/host_baselines/test_shared_host_baseline.py
"""

import json
import re

import pytest
from test_pi_firewall_and_maintenance import _reboot

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.host_manifest import MANIFEST

HOSTS = ("daniel-pi", "daniel-pi5", "daniel-box", "daniel-server")
CLUSTER_HOSTS = {"daniel-box", "daniel-server"}
SSHD_D = "/etc/ssh/sshd_config.d"
APT_LOCAL = "/etc/apt/apt.conf.d/52unattended-upgrades-local"
JOURNALD = "/etc/systemd/journald.conf.d/50-homelab.conf"
UNITS = "/usr/lib/systemd/system"
# fwupd runs only on daniel-box. The Pi's AIDE scan outgrew its memory
# and reset the board, so it has none.
TIMER_HOSTS = {
    "homelab-apt-autoremove.timer": set(HOSTS),
    "homelab-dpkg-purge.timer": set(HOSTS),
    "homelab-reboot.timer": set(HOSTS),
    "homelab-rkhunter-check.timer": set(HOSTS),
    "homelab-aide-check.timer": CLUSTER_HOSTS,
    "homelab-firmware-update.timer": {"daniel-box"},
}
# Whether each host's main sshd_config sets PermitRootLogin, as rkhunter.conf.local reads it.
ALLOW_SSH_ROOT_USER = {
    "daniel-pi": "unset",
    "daniel-pi5": "unset",
    "daniel-box": "no",
    "daniel-server": "no",
}
HOMELAB_TOOLS = ("uv", "vale", "flux", "dyff")


@pytest.fixture(scope="module", params=HOSTS)
def hostname(request) -> str:
    return request.param


@pytest.fixture(scope="module")
def package(hostname) -> host_mode.Package:
    return host_mode.render_host(hostname)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files[MANIFEST][0])


@pytest.fixture(scope="module")
def context(hostname) -> dict:
    return render_context(None, hostname, inventory=REPO_INVENTORY)


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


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
        _text(package, APT_LOCAL),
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
        script = _text(package, f"/usr/lib/homelab/{scan}-check")
        assert "source /usr/lib/homelab/homelab-check-lib.sh ||" in script
        assert "CREDENTIALS_DIRECTORY" not in script
        unit = _text(package, f"{UNITS}/homelab-{scan}-check.service")
        assert "LoadCredential" not in unit and "homelab-secrets" not in unit
    assert "healthchecks_ping_key" in package.credentials
    root = ALLOW_SSH_ROOT_USER[hostname]
    assert f"\nALLOW_SSH_ROOT_USER={root}\n" in _text(
        package, "/etc/rkhunter.conf.local"
    )


def test_the_weekly_reboot_pings_this_hosts_check(hostname, package, tmp_path, context):
    result, calls = _reboot(package, tmp_path, validate_failed=False)

    assert result.returncode == 0, result.stderr
    delay = context["weekly_reboot_shutdown_delay_minutes"]
    assert calls == [
        "curl -fs -m 10 --retry 5 --retry-delay 10 --retry-all-errors "
        f"https://hc-ping.com/fixture-key/weekly-reboot-{hostname}",
        f"shutdown -r +{delay}",
    ]


@pytest.mark.parametrize(
    "unit", ["apport.service", "fail2ban.service", "lxd-installer.socket"]
)
def test_every_host_holds_an_unwanted_unit_stopped_by_a_false_condition(
    package, manifest, unit
):
    dropin = _text(package, f"{UNITS}/{unit}.d/50-homelab.conf")
    assert dropin.endswith("ConditionPathExists=!/\n")
    # No policy, so reconcile restarts the unit when the drop-in lands: the stop runs without a
    # reboot and the condition skips the start.
    assert manifest["units"][unit] == {}


@pytest.mark.parametrize("tool", HOMELAB_TOOLS)
def test_the_cluster_hosts_put_each_homelab_tool_on_path(hostname, package, tool):
    if hostname not in CLUSTER_HOSTS:
        assert f"/usr/bin/{tool}" not in package.files
        return
    body, mode = package.files[f"/usr/bin/{tool}"]
    assert mode == 0o755
    assert f'exec /usr/lib/homelab/bin/{tool} "$@"' in body.decode()
    assert "homelab-tools" in package.depends
