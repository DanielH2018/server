#!/usr/bin/python3
"""Caps and checks how much of the /tmp and /dev/shm tmpfs each user but root may hold.

`cap-dev-shm` gives the cap to each user in the passwd database who has no limit on /dev/shm.
systemd mounts /dev/shm with quotas on and no limit, and sets a limit only for a regular user. A
user who has a limit keeps it, so `check` still reports one that systemd set too high.

`check` reads the limit the kernel holds for each of those users on both mounts. The mount options
and the user record only ask for the cap, and systemd can overwrite it when a user starts. It
prints one line per limit over the cap and exits 1, so the unit that runs it fails and
`SystemdUnitsFailed` pages. It changes nothing.

Both use quotactl_fd(2), which needs root to reach another user's quota.
"""

import argparse
import ctypes
import os
import pwd
import sys
from collections.abc import Callable

SYS_QUOTACTL_FD = 443
Q_GETQUOTA_USER = 0x800007 << 8
Q_SETQUOTA_USER = 0x800008 << 8
QIF_BLIMITS = 1
LIMIT_BLOCK = 1024
GIB = 1024**3
DEV_SHM = "/dev/shm"
MOUNTS = ("/tmp", DEV_SHM)


class Dqblk(ctypes.Structure):
    """`struct if_dqblk` of <linux/quota.h>. The limits count 1 KiB blocks, and 0 is no limit."""

    _fields_ = [
        ("bhardlimit", ctypes.c_uint64),
        ("bsoftlimit", ctypes.c_uint64),
        ("curspace", ctypes.c_uint64),
        ("ihardlimit", ctypes.c_uint64),
        ("isoftlimit", ctypes.c_uint64),
        ("curinodes", ctypes.c_uint64),
        ("btime", ctypes.c_uint64),
        ("itime", ctypes.c_uint64),
        ("valid", ctypes.c_uint32),
    ]


def quotactl(mount: str, command: int, uid: int, quota: Dqblk) -> None:
    """Run one quotactl_fd(2) command on `uid`'s quota of `mount`, which fills or reads `quota`.

    Raises:
        OSError: the kernel refused the call, as it does when `mount` carries no user quota.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if libc.syscall(SYS_QUOTACTL_FD, fd, command, uid, ctypes.byref(quota)):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), mount)
    finally:
        os.close(fd)


Quotactl = Callable[[str, int, int, Dqblk], None]


def hard_limit(mount: str, uid: int, call: Quotactl) -> int:
    """The bytes of `mount` the kernel lets `uid` hold, or 0 when it sets no limit."""
    quota = Dqblk()
    call(mount, Q_GETQUOTA_USER, uid, quota)
    return quota.bhardlimit * LIMIT_BLOCK


def over_cap(mount: str, limits: dict[str, int], cap_gib: int) -> list[str]:
    """One line for each user whose limit, in bytes, is absent (0) or above the cap."""
    return [
        f"{mount} quota of {name}: {f'{limit / GIB:.2f} GiB' if limit else 'no limit'}, "
        f"over the {cap_gib} GiB cap"
        for name, limit in limits.items()
        if not 0 < limit <= cap_gib * GIB
    ]


def cap_dev_shm(uids: dict[str, int], cap_gib: int, call: Quotactl = quotactl) -> None:
    """Give the cap to each user who has no limit on /dev/shm, and keep every other limit."""
    cap = Dqblk(bhardlimit=cap_gib * GIB // LIMIT_BLOCK, valid=QIF_BLIMITS)
    for uid in uids.values():
        if not hard_limit(DEV_SHM, uid, call):
            call(DEV_SHM, Q_SETQUOTA_USER, uid, cap)


def check(uids: dict[str, int], cap_gib: int, call: Quotactl = quotactl) -> list[str]:
    """One line for each limit, on either mount, that is absent or above the cap."""
    return [
        problem
        for mount in MOUNTS
        for problem in over_cap(
            mount,
            {name: hard_limit(mount, uid, call) for name, uid in uids.items()},
            cap_gib,
        )
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("cap-dev-shm", "check"))
    parser.add_argument(
        "cap_gib", type=int, help="the most GiB of each mount a user may hold"
    )
    args = parser.parse_args()
    uids = {user.pw_name: user.pw_uid for user in pwd.getpwall() if user.pw_uid}
    if args.action == "cap-dev-shm":
        cap_dev_shm(uids, args.cap_gib)
        return 0
    problems = check(uids, args.cap_gib)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
