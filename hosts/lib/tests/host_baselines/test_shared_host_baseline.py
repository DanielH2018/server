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
from test_pi_host_hardening import APPORT_DROPIN

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from lib.repo_paths import REPO
from reconcile_lib import lines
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
# The bytes initial_setup's tasks wrote to each path.
WRITTEN = {
    "/etc/audit/rules.d/hardening.rules": (
        "# Identity file changes\n"
        "-w /etc/passwd -p wa -k identity\n"
        "-w /etc/group -p wa -k identity\n"
        "-w /etc/shadow -p wa -k identity\n"
        "# SSH configuration changes\n"
        "-w /etc/ssh/sshd_config -p wa -k sshd\n"
        "-w /etc/ssh/sshd_config.d -p wa -k sshd\n"
        "# Privilege escalation changes\n"
        "-w /etc/sudoers -p wa -k actions\n"
        "-w /etc/sudoers.d -p wa -k actions\n"
    ),
    "/etc/modules-load.d/wireguard.conf": "wireguard\n",
    "/etc/systemd/coredump.conf.d/disable.conf": (
        "[Coredump]\nStorage=none\nProcessSizeMax=0\n"
    ),
}
SUDOERS = "/etc/sudoers.d/10-timestamp"
# No timestamp type: sudo-rs, 26.04's default sudo, refuses that setting.
SUDOERS_DIRECTIVE = "Defaults timestamp_timeout=60"
BLACKLIST = "/etc/modprobe.d/blacklist-rare-network.conf"
BLACKLIST_WRITTEN = (
    "install dccp /bin/true\n"
    "install sctp /bin/true\n"
    "install rds /bin/true\n"
    "install tipc /bin/true\n"
)
I915 = "/etc/modprobe.d/i915.conf"
LXD_INSTALLER_DROPIN = f"{UNITS}/lxd-installer.socket.d/50-homelab.conf"
FAIL2BAN_DROPIN = f"{UNITS}/fail2ban.service.d/50-homelab.conf"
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


def test_the_match_block_names_the_hosts_sys_user(package, context):
    match = _text(package, f"{SSHD_D}/90-homelab-match.conf")
    assert f"Match User {context['sys_user']}\n" in match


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
    "dst, mode",
    [
        ("/etc/audit/rules.d/hardening.rules", 0o640),
        ("/etc/modules-load.d/wireguard.conf", 0o644),
        ("/etc/systemd/coredump.conf.d/disable.conf", 0o644),
    ],
)
def test_each_shipped_file_holds_the_bytes_and_mode_its_task_wrote(package, dst, mode):
    data, shipped_mode = package.files[dst]
    assert data.decode() == WRITTEN[dst]
    assert shipped_mode == mode


def test_the_sudoers_file_holds_only_the_timeout_directive(package):
    data, shipped_mode = package.files[SUDOERS]
    directives = [
        ln for ln in data.decode().splitlines() if ln and not ln.startswith("#")
    ]
    assert directives == [SUDOERS_DIRECTIVE]
    assert shipped_mode == 0o440


def test_the_blacklist_edits_adopt_the_lines_the_task_wrote(package):
    edits = [edit for edit in package.lines if edit["path"] == BLACKLIST]
    assert [edit["line"] + "\n" for edit in edits] == BLACKLIST_WRITTEN.splitlines(
        keepends=True
    )
    adopted = BLACKLIST_WRITTEN
    for edit in edits:
        adopted = lines.with_line(adopted, edit)
    assert adopted == BLACKLIST_WRITTEN
    # kmod owns this path as a conffile, so a file entry would fail dpkg's unpack.
    assert BLACKLIST not in package.files


def test_only_daniel_server_ships_the_i915_option(hostname, package):
    if hostname != "daniel-server":
        assert I915 not in package.files
        return
    data, mode = package.files[I915]
    assert data == b"options i915 enable_guc=2\n"
    assert mode == 0o644


def test_every_host_drops_in_on_apport_and_reconcile_restarts_it(package, manifest):
    # A unit with a drop-in and no policy restarts when the drop-in lands, so apport's stop writes
    # fs.suid_dumpable 0 without a reboot.
    assert APPORT_DROPIN in package.files
    assert manifest["units"]["apport.service"] == {}


def test_every_host_stops_the_lxd_installer_socket(package, manifest):
    assert _text(package, LXD_INSTALLER_DROPIN).endswith("ConditionPathExists=!/\n")
    assert manifest["units"]["lxd-installer.socket"] == {}


def test_every_host_keeps_an_installed_fail2ban_from_running(package, manifest):
    # No policy, so reconcile's restart stops the daemon and the condition skips the start.
    assert _text(package, FAIL2BAN_DROPIN).endswith("ConditionPathExists=!/\n")
    assert manifest["units"]["fail2ban.service"] == {}


@pytest.mark.parametrize("tool", HOMELAB_TOOLS)
def test_the_cluster_hosts_put_each_homelab_tool_on_path(hostname, package, tool):
    if hostname not in CLUSTER_HOSTS:
        assert f"/usr/bin/{tool}" not in package.files
        return
    body, mode = package.files[f"/usr/bin/{tool}"]
    assert mode == 0o755
    assert f'exec /usr/lib/homelab/bin/{tool} "$@"' in body.decode()
    assert "homelab-tools" in package.depends
