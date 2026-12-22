"""/tmp and /dev/shm each carry a per-user block quota on the k3s nodes.

tmpfs pages are shared memory that MemAvailable does not count, so without the cap one user's
scratch files can hold GiBs of RAM until swap takes them.
"""

import json

import pytest
from _host_packages import package, shipped_text

DROP_IN = "/usr/lib/systemd/system/tmp.mount.d/50-homelab-tmp-quota.conf"
USER_RECORDS = ("/usr/lib/userdb/ubuntu.user", "/usr/lib/userdb/1000.user")
NODES = ("daniel-box", "daniel-server")


def mount_options(host: str) -> list[str]:
    for line in shipped_text(host, DROP_IN).splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "Options":
            return value.strip().split(",")
    raise AssertionError(f"{DROP_IN} on {host} sets no Options=")


@pytest.mark.parametrize("host", NODES)
def test_each_user_is_capped_at_4g(host: str):
    assert "x-systemd.graceful-option=usrquota_block_hardlimit=4G" in mount_options(
        host
    )


@pytest.mark.parametrize("path", USER_RECORDS)
@pytest.mark.parametrize("host", NODES)
def test_the_login_users_record_caps_both_mounts_and_repeats_its_passwd_entry(
    host: str, path: str
):
    """systemd gives a regular user 80% of each mount unless its record sets that limit.

    The record replaces the passwd entry in systemd's lookups, so its identity must match.
    """
    assert json.loads(shipped_text(host, path)) == {
        "userName": "ubuntu",
        "uid": 1000,
        "gid": 1000,
        "realName": "ubuntu",
        "homeDirectory": "/home/ubuntu",
        "shell": "/usr/bin/zsh",
        "tmpLimit": 4 * 1024**3,
        "devShmLimit": 4 * 1024**3,
    }


@pytest.mark.parametrize("host", NODES)
def test_the_quota_files_wait_for_a_reboot(host: str):
    """Restarting user-runtime-dir@1000 instead would unmount /run/user/1000 under live sessions."""
    activations = package(host).activations
    assert {activations.get(path) for path in (DROP_IN, *USER_RECORDS)} == {"reboot"}


@pytest.mark.parametrize("host", NODES)
def test_the_timer_checks_the_shipped_cap_only_once_the_reboot_has_applied_it(
    host: str,
):
    units = "/usr/lib/systemd/system"
    assert any(
        link.endswith("/homelab-tmp-quota-check.timer") for link in package(host).links
    )
    service = shipped_text(host, f"{units}/homelab-tmp-quota-check.service")
    assert "\nExecStart=/usr/lib/homelab/tmp-quota check 4\n" in service
    assert "\nConditionPathExists=!/run/homelab/reboot-pending\n" in service


@pytest.mark.parametrize("host", NODES)
def test_dev_shm_is_capped_before_logins_and_again_before_each_check(host: str):
    """PID 1 mounts /dev/shm with no per-user limit, so a unit sets one for the system users."""
    units = "/usr/lib/systemd/system"
    setter = "homelab-dev-shm-quota.service"
    assert f"{units}/multi-user.target.wants/{setter}" in package(host).links
    service = shipped_text(host, f"{units}/{setter}")
    assert "\nExecStart=/usr/lib/homelab/tmp-quota cap-dev-shm 4\n" in service
    assert "\nBefore=systemd-user-sessions.service\n" in service
    assert "\nRemainAfterExit=" not in service
    check = shipped_text(host, f"{units}/homelab-tmp-quota-check.service")
    assert f"\nWants={setter}\nAfter={setter}\n" in check


@pytest.mark.parametrize("host", NODES)
def test_the_drop_in_keeps_the_distribution_options(host: str):
    """Options= replaces the whole list, so dropping one of these changes /tmp itself."""
    options = mount_options(host)
    for kept in (
        "mode=1777",
        "strictatime",
        "nosuid",
        "nodev",
        "size=50%%",
        "nr_inodes=1m",
        "x-systemd.graceful-option=usrquota",
    ):
        assert kept in options
