"""`tmp-quota` caps only users with no /dev/shm limit, and flags each limit over the cap."""

import pytest
from tmp_quota import (
    DEV_SHM,
    GIB,
    LIMIT_BLOCK,
    Q_GETQUOTA_USER,
    QIF_BLIMITS,
    cap_dev_shm,
    check,
)

UIDS = {"claude": 900, "ubuntu": 1000}


class FakeKernel:
    """Holds each user's hard limit in bytes, keyed by mount and uid; an unset one reads 0."""

    def __init__(self, limits):
        self.limits = limits

    def quotactl(self, mount, command, uid, quota):
        if command == Q_GETQUOTA_USER:
            quota.bhardlimit = self.limits.get((mount, uid), 0) // LIMIT_BLOCK
        elif quota.valid & QIF_BLIMITS:
            self.limits[mount, uid] = quota.bhardlimit * LIMIT_BLOCK


def test_cap_dev_shm_caps_a_user_with_no_limit_and_keeps_every_other_limit():
    kernel = FakeKernel({(DEV_SHM, 1000): 12 * GIB})
    cap_dev_shm(UIDS, 4, kernel.quotactl)
    assert kernel.limits == {(DEV_SHM, 900): 4 * GIB, (DEV_SHM, 1000): 12 * GIB}


def capped_kernel():
    return FakeKernel({(m, u): 4 * GIB for m in ("/tmp", DEV_SHM) for u in (900, 1000)})


def test_users_at_the_cap_on_both_mounts_are_clean():
    assert check(UIDS, 4, capped_kernel().quotactl) == []


@pytest.mark.parametrize("mount", ["/tmp", DEV_SHM])
@pytest.mark.parametrize(("limit", "held"), [(12 * GIB, "12.00 GiB"), (0, "no limit")])
def test_a_user_past_the_cap_on_one_mount_is_flagged(mount, limit, held):
    kernel = capped_kernel()
    kernel.limits[mount, 1000] = limit
    assert check(UIDS, 4, kernel.quotactl) == [
        f"{mount} quota of ubuntu: {held}, over the 4 GiB cap"
    ]
