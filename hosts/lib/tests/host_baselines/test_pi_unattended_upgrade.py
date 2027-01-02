"""What bounds daniel-pi0's weekly unattended upgrade run.

The `pi-tuning` component ships a drop-in for `apt-daily-upgrade.service` and its timer, and two
apt drop-ins: one runs the upgrade as one dpkg step, one leaves old kernels installed. docs/hosts/pi-host-tuning-record.md has the
measurements behind each limit.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_unattended_upgrade.py
"""

import re

import _host_packages
import pytest

from renderer.renderer_lib import host as host_mode

SERVICE_DROPIN = "/usr/lib/systemd/system/apt-daily-upgrade.service.d/50-homelab.conf"
TIMER_DROPIN = "/usr/lib/systemd/system/apt-daily-upgrade.timer.d/50-homelab.conf"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-pi0")


def _service(package: host_mode.Package) -> str:
    return package.files[SERVICE_DROPIN][0].decode().split("[Service]", 1)[1]


def _upgrade_setting(package: host_mode.Package, name: str) -> str | None:
    """The value apt reads: apt.conf.d files load in name order, the last one wins."""
    found = None
    for dst in sorted(package.files):
        if dst.startswith("/etc/apt/apt.conf.d/"):
            values = re.findall(
                rf'^Unattended-Upgrade::{name} "(\w+)";',
                package.files[dst][0].decode(),
                re.M,
            )
            found = values[-1] if values else found
    return found


def test_the_unattended_upgrade_run_caps_card_reads_cpu_and_memory(
    package,
):
    """The run's swap-ins held the SD card at 100% busy, and the Pi's scrapes and ssh failed."""
    service = _service(package)
    assert re.search(r"^MemoryHigh=\d+M$", service, re.M)
    assert re.search(r"^IOReadIOPSMax=/dev/mmcblk0 \d+$", service, re.M)
    assert re.search(r"^IOReadBandwidthMax=/dev/mmcblk0 \d+M$", service, re.M)
    # mq-deadline ignores the weight and class controls; a write cap stalls ext4's journal.
    assert not re.search(r"^IO(Weight|Scheduling\w+|Write\w+)=", service, re.M)
    weight = re.search(r"^CPUWeight=(\d+)$", service, re.M)
    assert weight and int(weight[1]) < 100


def test_the_unattended_upgrade_runs_weekly_on_a_day_other_than_sunday(package):
    """A daily run thrashed swap for hours; Sunday's reboot boots the kernel the run installed."""
    timer = package.files[TIMER_DROPIN][0].decode()
    days = re.findall(r"^OnCalendar=(Mon|Tue|Wed|Thu|Fri|Sat) \*-\*-\* ", timer, re.M)
    assert len(days) == 1, timer


def test_only_daniel_pi_runs_the_unattended_upgrade_without_minimal_steps(package):
    """Each minimal step re-solved the apt cache from swap on the Pi's SD card."""
    assert _upgrade_setting(package, "MinimalSteps") == "false"
    for host in ("daniel-box", "daniel-server"):
        other = _host_packages.package(host)
        assert _upgrade_setting(other, "MinimalSteps") is None, host


def test_only_daniel_pi_leaves_old_kernels_to_the_sunday_clean_up(package):
    """Both hosts take the shared drop-in's "true"; the Pi's own file sorts after it."""
    setting = "Remove-Unused-Kernel-Packages"
    assert _upgrade_setting(package, setting) == "false"
    assert _upgrade_setting(_host_packages.package("daniel-box"), setting) == "true"


def test_the_weekly_reboot_waits_for_a_running_upgrade(package):
    """A reboot in the middle of a kernel install can leave the Pi unable to boot."""
    unit = package.files[SERVICE_DROPIN][0].decode().split("[Service]", 1)[0]
    assert re.search(r"^\[Unit\]\nBefore=homelab-reboot\.service$", unit, re.M)
