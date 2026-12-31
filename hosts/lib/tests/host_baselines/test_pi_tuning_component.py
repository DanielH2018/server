"""The optimize_pi role's subjects as packaged components on daniel-pi0.

These tests hold what `pi-tuning`, `pi-node-exporter` and `pi-resolver` ship: each edit adopts
the line Ansible wrote, the patched Log2Ram differs from upstream only by `--sparse`, and the
textfile directory exists with M3's owner contract.
`test_pi_log_tmpfs.py` holds what fills the 128 MB log2ram tmpfs, and
`test_pi_unattended_upgrade.py` what bounds the weekly unattended upgrade run. The unit tests of
the node exporter stay beside the code they read, in `hosts/tests/`.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_tuning_component.py
"""

import difflib
import re

import _host_packages
import pytest

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from lib.proc_testing import run
from lib.render_context import render_context
from lib.repo_paths import REPO
from reconcile_lib import lines
from renderer.renderer_lib import host as host_mode

COMPONENTS = REPO / "hosts" / "components"
LOG2RAM_CONF = "/etc/log2ram.conf"
AUDITD_CONF = "/etc/audit/auditd.conf"
ACCT_LOGROTATE = "/etc/logrotate.d/acct"
WATCHDOG_RESTART = "try-restart:watchdog.service"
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


# Log2Ram's patched copy.


def sparse_problems(upstream: str, patched: str) -> list[str]:
    """Every way the packaged log2ram differs from upstream beyond dropping `--sparse`."""
    problems = []
    diff = [
        line
        for line in difflib.unified_diff(
            upstream.splitlines(), patched.splitlines(), lineterm="", n=0
        )
        if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    removed = [line[1:] for line in diff if line[0] == "-"]
    added = [line[1:] for line in diff if line[0] == "+"]
    if len(removed) != 2 or len(added) != 2:
        problems.append(
            f"{len(removed)} lines removed and {len(added)} added, not 2 and 2"
        )
    for old, new in zip(removed, added, strict=False):
        if old.replace(" --sparse", "", 1) != new or "--inplace" not in new:
            problems.append(f"{new.strip()!r} is not {old.strip()!r} less ' --sparse'")
    return problems


def test_the_packaged_log2ram_differs_from_upstream_only_by_the_two_sparse_words():
    upstream = (COMPONENTS / "pi-tuning/vendor/log2ram-1.7.2").read_text()
    patched = (COMPONENTS / "pi-tuning/templates/log2ram").read_text()
    assert sparse_problems(upstream, patched) == []
    assert patched.count("--inplace --no-whole-file --delete-after") == 2


def test_a_copy_that_drops_inplace_or_edits_another_line_is_flagged():
    upstream = (COMPONENTS / "pi-tuning/vendor/log2ram-1.7.2").read_text()
    no_inplace = upstream.replace(" --sparse --inplace", "")
    assert sparse_problems(upstream, no_inplace) != []
    other = upstream.replace(" --sparse", "").replace("USE_RSYNC", "USE_CP", 1)
    assert sparse_problems(upstream, other) != []


def test_log2ram_runs_the_packaged_copy_and_no_live_restart_follows_a_change(package):
    dropin = _text(package, "/usr/lib/systemd/system/log2ram.service.d/50-homelab.conf")
    for verb in ("start", "stop"):
        assert f"Exec{verb.title()}=/usr/lib/homelab/log2ram {verb}\n" in dropin
    assert "ExecReload=/usr/lib/homelab/log2ram write\n" in dropin
    # Each assignment resets the packaged command first, or systemd would run both.
    assert dropin.count("ExecStart=\n") == dropin.count("ExecStop=\n") == 1
    assert package.files["/usr/lib/homelab/log2ram"][1] == 0o755
    assert "/usr/bin/log2ram" not in package.files
    # Restarting log2ram unmounts /var/log under whatever is writing to it.
    assert package.policies["log2ram.service"] == "manual"


@pytest.mark.parametrize("flushed", [False, True], ids=["at-boot", "mid-boot"])
def test_a_log2ram_start_clears_the_active_journals_only_before_the_flush(
    package, tmp_path, flushed
):
    """A file of the present boot exists only once journald has flushed, so that start keeps all."""
    dropin = _text(package, "/usr/lib/systemd/system/log2ram.service.d/50-homelab.conf")
    [command] = re.findall(r"^ExecStartPre=-/bin/sh -c '(.+)'$", dropin, re.M)
    journal = tmp_path / "journal" / "0123abcd"
    journal.mkdir(parents=True)
    active = {"system.journal", "user-1000.journal"}
    archives = {"system@f6a4-11195-0006.journal", "user-1000@f6a4-11194-0006.journal"}
    for name in active | archives:
        (journal / name).touch()
    flag = tmp_path / "flushed"
    if flushed:
        flag.touch()
    assert "/var/log/journal/" in command and "/run/systemd/journal/flushed" in command
    command = command.replace("/var/log/journal", str(tmp_path / "journal")).replace(
        "/run/systemd/journal/flushed", str(flag)
    )
    run(["/bin/sh", "-c", command], check=True)
    left = {path.name for path in journal.iterdir()}
    assert left == (active | archives if flushed else archives)


def test_log2ram_is_held_at_every_boot_and_reconcile_once_it_is_installed(package):
    unit = "homelab-log2ram-hold.service"
    text = _text(package, f"/usr/lib/systemd/system/{unit}")
    assert "/usr/lib/systemd/system/multi-user.target.wants/" + unit in package.links
    # Reconcile starts an enabled unit only while it is inactive and not manual.
    assert unit not in package.policies
    assert not re.search(r"^RemainAfterExit=", text, re.M)
    assert "Type=oneshot\n" in text
    assert "ConditionPathExists=/var/lib/dpkg/info/log2ram.list\n" in text
    assert re.search(r"^ExecStart=/usr/bin/apt-mark .*\bhold log2ram$", text, re.M)


def test_the_log2ram_hold_is_reapplied_daily_before_the_unattended_upgrade(package):
    """The updater runs reconcile only when a package changes, so a timer re-applies the hold."""
    timer = _text(package, "/usr/lib/systemd/system/homelab-log2ram-hold.timer")
    assert "homelab-log2ram-hold.timer" in package.enable_links()

    def minute(text: str) -> int:
        found = re.findall(r"^OnCalendar=(?:\w{3} )?\*-\*-\* (\d\d):(\d\d)", text, re.M)
        assert len(found) == 1, text
        return int(found[0][0]) * 60 + int(found[0][1])

    hold = minute(timer)
    update = minute(_text(package, APT_DROPINS["apt-daily.timer"]))
    upgrade = minute(_text(package, APT_DROPINS["apt-daily-upgrade.timer"]))
    # apt-daily's RandomizedDelaySec=10min plus its four-minute run.
    assert update + 14 < hold < upgrade
    assert re.search(r"^RandomizedDelaySec=0$", timer, re.M)


# The line arm: each edit adopts what Ansible wrote.

# (path, the line Ansible's task wrote or the stock line it replaces, the action)
ADOPTED = [
    ("/boot/firmware/config.txt", "gpu_mem=16", "reboot"),
    ("/boot/firmware/config.txt", "dtparam=watchdog=on", "reboot"),
    ("/etc/default/zramswap", "PERCENT=100", "reboot"),
    ("/etc/default/zramswap", "#ALGO=lz4", "reboot"),
    (LOG2RAM_CONF, "SIZE=128M", "reboot"),
    (LOG2RAM_CONF, "ZL2R=false", "reboot"),
    (LOG2RAM_CONF, "LOG_DISK_SIZE=256M", "reboot"),
    (LOG2RAM_CONF, "COMP_ALG=lz4", "reboot"),
    ("/etc/watchdog.conf", "#watchdog-device\t= /dev/watchdog", WATCHDOG_RESTART),
    ("/etc/watchdog.conf", "max-load-1 = 24", WATCHDOG_RESTART),
    (AUDITD_CONF, "max_log_file = 8", "try-restart:auditd.service"),
    (AUDITD_CONF, "num_logs = 5", "try-restart:auditd.service"),
    (AUDITD_CONF, "space_left = 75", "try-restart:auditd.service"),
    (AUDITD_CONF, "admin_space_left = 50", "try-restart:auditd.service"),
    (AUDITD_CONF, "admin_space_left_action = SUSPEND", "try-restart:auditd.service"),
    ("/etc/locale.gen", "# en_US.UTF-8 UTF-8", "locale-gen"),
    (ACCT_LOGROTATE, "\trotate 30", None),  # 26.04's acct stanza, tab-indented
    (ACCT_LOGROTATE, "\tdaily", None),
]


@pytest.mark.parametrize(("path", "stock", "action"), ADOPTED)
def test_each_edit_replaces_the_line_ansible_left_and_names_its_activation(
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


# auditd's free-space thresholds.

LOG_TMPFS_LOW_WATER_MB = 13


def audit_space_problems(settings: dict[str, str]) -> list[str]:
    """Each way auditd.conf's free-space settings stop auditd logging on the log tmpfs."""
    problems = []
    space_left, admin = int(settings["space_left"]), int(settings["admin_space_left"])
    if admin >= space_left:
        problems.append(
            "admin_space_left is not below space_left: auditd will not start"
        )
    if space_left > LOG_TMPFS_LOW_WATER_MB:
        problems.append(
            f"space_left = {space_left} MB is more than the tmpfs keeps free"
        )
    if settings["admin_space_left_action"].upper() in {"SUSPEND", "SINGLE", "HALT"}:
        problems.append("a write below admin_space_left stops logging until a restart")
    return problems


def test_auditd_free_space_settings_fit_the_log_tmpfs_is_clean(package):
    edits = _edits(package, AUDITD_CONF)
    settings = dict(line.split(" = ") for line in edits)
    assert audit_space_problems(settings) == []
    # An unanchored `space_left` would also rewrite the action line beside it.
    assert not re.search(
        edits["space_left = 10"]["regexp"], "space_left_action = SYSLOG"
    )


def test_auditd_packaged_free_space_settings_are_flagged():
    stock = {
        "space_left": "75",
        "admin_space_left": "50",
        "admin_space_left_action": "SUSPEND",
    }
    assert audit_space_problems(stock) == [
        "space_left = 75 MB is more than the tmpfs keeps free",
        "a write below admin_space_left stops logging until a restart",
    ]
    swapped = {**stock, "space_left": "5", "admin_space_left": "10"}
    assert "auditd will not start" in audit_space_problems(swapped)[0]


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
    for name in ("dbus-daemon", "sshd", "watchdog", "systemd"):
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
    """A vendored upstream file is the one thing a component directory holds and never ships."""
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
    assert {p.name for p in on_disk - shipped} == {"log2ram-1.7.2"}
