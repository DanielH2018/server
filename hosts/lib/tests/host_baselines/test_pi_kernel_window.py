"""The Pi's kernel packages install on Sunday, never in the daily unattended upgrade.

The `pi-tuning` component ships an apt drop-in that keeps the kernel packages out of
unattended-upgrades, and homelab-kernel-upgrade.timer, which installs them before the weekly
reboot. docs/hosts/pi-host-tuning-record.md has the measurements behind the window.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_kernel_window.py
"""

import re

import pytest

from renderer.renderer_lib import host as host_mode

KERNEL_WINDOW = "/etc/apt/apt.conf.d/53homelab-pi-kernel-window"
SHARED_POLICY = "/etc/apt/apt.conf.d/52unattended-upgrades-local"
KERNEL_UNIT = "/usr/lib/systemd/system/homelab-kernel-upgrade.service"
KERNEL_TIMER = "/usr/lib/systemd/system/homelab-kernel-upgrade.timer"
REBOOT_TIMER = "/usr/lib/systemd/system/homelab-reboot.timer"
UPGRADE_TIMER = "/usr/lib/systemd/system/apt-daily-upgrade.timer.d/50-homelab.conf"
# apt-daily-upgrade's RandomizedDelaySec, and the longest measured kernel install or removal.
UPGRADE_DELAY_MIN = 10
KERNEL_INSTALL_MIN = 35
# The Pi's kernel packages under Ubuntu 26.04, from `dpkg-query -W 'linux-*'`.
PI_KERNEL_PACKAGES = (
    "linux-raspi",
    "linux-image-raspi",
    "linux-headers-raspi",
    "linux-image-7.0.0-1024-raspi",
    "linux-modules-7.0.0-1024-raspi",
    "linux-headers-7.0.0-1024-raspi",
    "linux-tools-7.0.0-1024-raspi",
    "linux-main-modules-zfs-7.0.0-1024-raspi",
    "linux-raspi-headers-7.0.0-1024",
    "linux-raspi-tools-7.0.0-1024",
)
PI_NON_KERNEL_PACKAGES = (
    "linux-firmware",
    "linux-firmware-raspi",
    "linux-libc-dev",
    "linux-tools-common",
    "linux-base",
)


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-pi")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _apt_settings(text: str) -> tuple[list[str], dict[str, str]]:
    """The drop-in's blacklist patterns and its scalar settings."""
    blacklist = re.findall(
        r'^Unattended-Upgrade::Package-Blacklist:: "([^"]*)";', text, re.M
    )
    scalars = dict(re.findall(r'^([\w:-]*[\w-])\s+"([^"]*)";', text, re.M))
    return blacklist, scalars


def _blacklisted(patterns: list[str], name: str) -> bool:
    """Whether unattended-upgrade skips `name`; it applies each pattern with re.match."""
    return any(re.match(p, name) for p in patterns)


def _minute(text: str, calendar: str) -> int:
    """The minute of the day of the one `OnCalendar=<calendar> HH:MM` line in `text`."""
    found = re.findall(rf"^OnCalendar={calendar} (\d\d):(\d\d)", text, re.M)
    assert len(found) == 1, text
    return int(found[0][0]) * 60 + int(found[0][1])


def test_the_daily_upgrade_skips_every_kernel_package_and_no_other_package(package):
    patterns, scalars = _apt_settings(_text(package, KERNEL_WINDOW))
    assert patterns
    for name in PI_KERNEL_PACKAGES:
        assert _blacklisted(patterns, name), name
    for name in PI_NON_KERNEL_PACKAGES:
        assert not _blacklisted(patterns, name), name
    assert scalars == {"Unattended-Upgrade::Remove-Unused-Kernel-Packages": "false"}


def test_the_last_apt_file_to_set_kernel_removal_turns_it_off(package):
    """apt reads apt.conf.d in name order, so the last file's scalar wins."""
    settings = {
        dst: re.search(
            r'^Unattended-Upgrade::Remove-Unused-Kernel-Packages "(\w+)";',
            _text(package, dst),
            re.M,
        )
        for dst in package.files
        if dst.startswith("/etc/apt/apt.conf.d/")
    }
    setters = sorted(dst for dst, found in settings.items() if found)
    assert SHARED_POLICY in setters
    last = settings[setters[-1]]
    assert last and last[1] == "false", setters[-1]


def test_the_sunday_run_installs_only_what_the_daily_run_skips(package):
    patterns, _ = _apt_settings(_text(package, KERNEL_WINDOW))
    unit = _text(package, KERNEL_UNIT)
    command = re.search(r"^ExecStart=/usr/bin/apt-get install (.+)$", unit, re.M)
    assert command, unit
    words = command[1].split()
    targets = [
        w
        for i, w in enumerate(words)
        if w[0] != "-" and (i == 0 or words[i - 1] != "-o")
    ]
    assert targets == ["linux-raspi"]
    assert all(_blacklisted(patterns, t) for t in targets)
    assert "--only-upgrade" in words


def test_the_kernel_install_runs_on_sunday_and_holds_off_the_weekly_reboot(package):
    """A reboot in the middle of a kernel install can leave the Pi unable to boot."""
    unit = _text(package, KERNEL_UNIT)
    timer = _text(package, KERNEL_TIMER)
    assert "homelab-kernel-upgrade.timer" in package.enable_links()
    assert re.search(r"^Before=homelab-reboot\.service$", unit, re.M)
    assert not re.search(r"^TimeoutStartSec=", unit, re.M)
    assert not re.search(r"^\[Install\]", unit, re.M)
    assert re.search(r"^Persistent=false$", timer, re.M)

    install = _minute(timer, r"Sun \*-\*-\*")
    reboot = _minute(_text(package, REBOOT_TIMER), r"Sun \*-\*-\*")
    upgrade = _minute(_text(package, UPGRADE_TIMER), r"\*-\*-\*")
    assert upgrade + UPGRADE_DELAY_MIN < install
    assert install + 2 * KERNEL_INSTALL_MIN <= reboot
