"""The optimize_pi role's subjects as packaged components on daniel-pi0.

These tests hold what `pi-tuning`, `pi-node-exporter` and `pi-resolver` ship: each edit adopts
the line on the host, and the textfile directory exists with M3's owner contract.
`test_pi_unattended_upgrade.py` holds what bounds the weekly unattended upgrade run. The unit tests of
the node exporter stay beside the code they read, in `hosts/tests/`.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_tuning_component.py
"""

import re

import _host_packages
import pytest

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from renderer.renderer_lib.context import render_context
from lib.repo_paths import REPO
from reconcile_lib import lines
from renderer.renderer_lib import host as host_mode

COMPONENTS = REPO / "hosts" / "components"
AUDITD_CONF = "/etc/audit/auditd.conf"
ACCT_LOGROTATE = "/etc/logrotate.d/acct"
APT_DROPINS = {
    "apt-daily.timer": "/usr/lib/systemd/system/apt-daily.timer.d/50-homelab.conf",
    "apt-daily-upgrade.timer": "/usr/lib/systemd/system/apt-daily-upgrade.timer.d/50-homelab.conf",
}
QUIET_WINDOW = range(3, 6)  # 03:00-05:59 UTC, between the midnight cluster and 06:00


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _edits(package: host_mode.Package, path: str) -> dict[str, dict]:
    """The package's edits of `path`, by the line each declares."""
    return {e["line"]: e for e in package.lines if e["path"] == path}


# The line arm: each edit adopts the line on the host.

# (path, the line on daniel-pi0 before the edit, the action)
ADOPTED = [
    ("/boot/firmware/config.txt", "gpu_mem=16", "reboot"),
    ("/boot/firmware/config.txt", "dtparam=watchdog=on", "reboot"),
    ("/etc/default/zramswap", "PERCENT=100", "reboot"),
    ("/etc/default/zramswap", "#ALGO=lz4", "reboot"),
    (AUDITD_CONF, "max_log_file = 4", "try-restart:auditd.service"),
    (AUDITD_CONF, "num_logs = 3", "try-restart:auditd.service"),
    (AUDITD_CONF, "space_left = 10", "try-restart:auditd.service"),
    (AUDITD_CONF, "admin_space_left = 5", "try-restart:auditd.service"),
    (AUDITD_CONF, "admin_space_left_action = ROTATE", "try-restart:auditd.service"),
    ("/etc/locale.gen", "# en_US.UTF-8 UTF-8", "locale-gen"),
    (ACCT_LOGROTATE, "\trotate 3", None),
    (ACCT_LOGROTATE, "\tsize 10M", None),
]


@pytest.mark.parametrize(("path", "stock", "action"), ADOPTED)
def test_each_edit_replaces_the_line_on_the_host_and_names_its_activation(
    package, path, stock, action
):
    matching = [
        e for e in package.lines if e["path"] == path and re.search(e["regexp"], stock)
    ]
    assert len(matching) == 1, f"{path}: {len(matching)} edits match {stock!r}"
    assert re.search(matching[0]["regexp"], matching[0]["line"])
    assert package.activations.get(path) == action


UPDATE_NOTIFIER = "/etc/apt/apt.conf.d/99update-notifier"
# Ubuntu 26.04's stock conffile, md5 8c8636b1123964162e9a1127f237ba7b, per dpkg on daniel-pi0.
STOCK_UPDATE_NOTIFIER = (
    'DPkg::Post-Invoke {"if [ -d /var/lib/update-notifier ]; then touch'
    " /var/lib/update-notifier/dpkg-run-stamp; fi;"
    ' /usr/lib/update-notifier/update-motd-updates-available 2>/dev/null || true";};\n'
    'APT::Update::Post-Invoke-Success {"/usr/lib/update-notifier/update-motd-updates-available'
    ' 2>/dev/null || true";};\n'
)


def test_no_apt_hook_runs_apt_check_and_a_second_run_changes_nothing(package):
    edits = [e for e in package.lines if e["path"] == UPDATE_NOTIFIER]
    once = STOCK_UPDATE_NOTIFIER
    for edit in edits:
        once = lines.with_line(once, edit)
    assert "update-motd-updates-available" not in once
    assert once.count("\n") == STOCK_UPDATE_NOTIFIER.count("\n")
    twice = once
    for edit in edits:
        twice = lines.with_line(twice, edit)
    assert twice == once


# The apt timers.


def dropin_problem(content: str) -> str | None:
    """The failure message for a timer drop-in's content, else None."""
    lines = [
        ln.strip()
        for ln in content.splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    calendars = [ln for ln in lines if ln.startswith("OnCalendar=")]
    if "[Timer]" not in lines:
        return "no [Timer] section"
    if not calendars or calendars[0] != "OnCalendar=":
        return "the first OnCalendar= is not empty, so the packaged schedule stays live too"
    if len(calendars) != 2:
        return (
            f"expected exactly one schedule after the reset, found {len(calendars) - 1}"
        )
    return None


def test_both_apt_timers_reset_before_they_schedule_inside_the_quiet_window(package):
    at = {}
    for unit, dst in APT_DROPINS.items():
        text = _text(package, dst)
        assert dropin_problem(text) is None, unit
        found = re.search(r"^OnCalendar=(?:\w{3} )?\*-\*-\* (\d\d):(\d\d)$", text, re.M)
        assert found, unit
        hour, minute = found.groups()
        assert int(hour) in QUIET_WINDOW, f"{unit} fires at {hour}:{minute}"
        at[unit] = f"{hour}:{minute}"
    assert at["apt-daily.timer"] < at["apt-daily-upgrade.timer"], (
        "update runs before upgrade"
    )


def test_a_drop_in_that_only_adds_a_schedule_is_flagged():
    assert dropin_problem("[Timer]\nOnCalendar=*-*-* 04:20\n") is not None


# earlyoom.


def test_earlyoom_keeps_a_non_binding_swap_guard_and_protects_the_processes_that_start_containers(
    package,
):
    dropin = _text(
        package, "/usr/lib/systemd/system/earlyoom.service.d/50-homelab.conf"
    )
    assert "\nEnvironmentFile=\n" in dropin
    (args,) = re.findall(r'^Environment="EARLYOOM_ARGS=(.*)"$', dropin, re.M)
    # `-s 100,100` makes both swap thresholds always true, so memory alone decides.
    assert " -s 100,100 " in args and args.startswith("-m 10 ")
    found = re.search(r"--avoid '([^']*)'", args)
    assert found
    avoid = found.group(1)
    for name in ("dbus-daemon", "sshd", "systemd"):
        assert name in avoid, name


# The node exporter's textfile directory.


def test_the_tmpfiles_line_is_m3s_owner_contract(package):
    user = render_context(None, "daniel-pi0", inventory=REPO_INVENTORY)["sys_user"]
    text = _text(package, "/usr/lib/tmpfiles.d/homelab-node-exporter.conf")
    lines = [ln.split() for ln in text.splitlines() if ln.startswith("d ")]
    assert lines == [
        ["d", "/var/lib/node-exporter-textfile", "2775", "root", user, "-"]
    ]


def test_the_component_directories_hold_only_files_the_specs_ship():
    shipped = set()
    for name in (
        "pi-tuning",
        "pi-node-exporter",
        "pi-resolver",
    ):
        spec: dict = as_object(
            yaml_fast.safe_load((COMPONENTS / name / "component.yml").read_text()),
            f"{name} component.yml",
        )
        shipped |= {
            (COMPONENTS / name / e["src"]).resolve()
            for e in spec.get("files", [])
            if not e["src"].startswith("role:")
        }
    on_disk = {
        p.resolve()
        for name in ("pi-tuning", "pi-node-exporter")
        for p in (COMPONENTS / name).rglob("*")
        if p.is_file() and p.name not in ("component.yml", "CLAUDE.md")
    }
    assert on_disk - shipped == set()
