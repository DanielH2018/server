"""The /tmp tmpfs carries a per-user block quota on the k3s nodes.

tmpfs pages are shared memory that MemAvailable does not count, so without the cap one user's
scratch files can hold GiBs of RAM until swap takes them.
"""

import pytest
from _host_packages import shipped_text

DROP_IN = "/usr/lib/systemd/system/tmp.mount.d/50-homelab-tmp-quota.conf"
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
