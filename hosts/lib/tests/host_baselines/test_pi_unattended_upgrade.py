"""What bounds daniel-pi's weekly unattended upgrade run.

The `pi-tuning` component ships a drop-in for `apt-daily-upgrade.service` and its timer, and an
apt drop-in that runs the upgrade as one dpkg step. docs/hosts/pi-host-tuning-record.md has the
measurements behind each limit.

Run: uv run pytest hosts/lib/tests/host_baselines/test_pi_unattended_upgrade.py
"""

import re

import pytest

from renderer.renderer_lib import host as host_mode

SERVICE_DROPIN = "/usr/lib/systemd/system/apt-daily-upgrade.service.d/50-homelab.conf"
TIMER_DROPIN = "/usr/lib/systemd/system/apt-daily-upgrade.timer.d/50-homelab.conf"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-pi")


def _service(package: host_mode.Package) -> str:
    return package.files[SERVICE_DROPIN][0].decode().split("[Service]", 1)[1]


def _minimal_steps(package: host_mode.Package) -> str | None:
    """The MinimalSteps value apt reads: apt.conf.d files load in name order, the last one wins."""
    found = None
    for dst in sorted(package.files):
        if dst.startswith("/etc/apt/apt.conf.d/"):
            values = re.findall(
                r'^Unattended-Upgrade::MinimalSteps "(\w+)";',
                package.files[dst][0].decode(),
                re.M,
            )
            found = values[-1] if values else found
    return found


def test_every_unattended_upgrade_run_syncs_the_log_tmpfs_to_the_card_first(package):
    """A reset during the run would otherwise restore /var/log from the 23:55 write."""
    assert re.search(
        r"^ExecStartPre=-/usr/bin/systemctl reload log2ram\.service$",
        _service(package),
        re.M,
    )


def test_the_unattended_upgrade_run_carries_a_memory_ceiling(package):
    """An unbounded run pushed sshd, the log shipper and dockerd into swap for over 8 hours."""
    assert re.search(r"^MemoryHigh=\d+M$", _service(package), re.M)


def test_the_unattended_upgrade_run_caps_its_card_reads_and_cpu_share(package):
    """The run's swap-ins held the SD card at 100% busy, and the Pi's scrapes and ssh failed."""
    service = _service(package)
    assert re.search(r"^IOReadIOPSMax=/dev/mmcblk0 \d+$", service, re.M)
    assert re.search(r"^IOReadBandwidthMax=/dev/mmcblk0 \d+M$", service, re.M)
    # mq-deadline ignores the weight and class controls; a write cap stalls ext4's journal.
    assert not re.search(r"^IO(Weight|Scheduling\w+|Write\w+)=", service, re.M)
    weight = re.search(r"^CPUWeight=(\d+)$", service, re.M)
    assert weight and int(weight[1]) < 100


def test_the_unattended_upgrade_runs_weekly_on_a_day_other_than_sunday(package):
    """A daily run thrashed swap for hours; Sunday holds the kernel install and the reboot."""
    timer = package.files[TIMER_DROPIN][0].decode()
    days = re.findall(r"^OnCalendar=(Mon|Tue|Wed|Thu|Fri|Sat) \*-\*-\* ", timer, re.M)
    assert len(days) == 1, timer


def test_only_daniel_pi_runs_the_unattended_upgrade_without_minimal_steps(package):
    """Each minimal step re-solved the apt cache from swap on the Pi's SD card."""
    # fact: hosts/components/pi-tuning/CLAUDE.md#The weekly unattended upgrade's limits on daniel-pi
    assert _minimal_steps(package) == "false"
    for host in ("daniel-box", "daniel-server"):
        assert _minimal_steps(host_mode.render_host(host)) is None, host
