#!/usr/bin/python3
"""Fails when the kernel lets any user but root hold more of the /tmp tmpfs than the cap.

The mount options and the user record only ask for the cap, and systemd can overwrite it when a
user starts. This reads the limit the kernel holds, with quotactl_fd(2), for each user in the
passwd database. It prints one line per user over the cap and exits 1, so the unit that runs it
fails and `SystemdUnitsFailed` pages. It changes nothing. A read of another user's quota needs
root.
"""

import argparse
import ctypes
import os
import pwd
import sys

SYS_QUOTACTL_FD = 443
Q_GETQUOTA_USER = 0x800007 << 8
LIMIT_BLOCK = 1024
GIB = 1024**3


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


def hard_limit(uid: int) -> int:
    """The bytes of /tmp the kernel lets `uid` hold, or 0 when it sets no limit.

    Raises:
        OSError: the kernel refused the read, as it does when /tmp carries no user quota.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    quota = Dqblk()
    fd = os.open("/tmp", os.O_RDONLY | os.O_DIRECTORY)
    try:
        if libc.syscall(SYS_QUOTACTL_FD, fd, Q_GETQUOTA_USER, uid, ctypes.byref(quota)):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), "/tmp")
    finally:
        os.close(fd)
    return quota.bhardlimit * LIMIT_BLOCK


def over_cap(limits: dict[str, int], cap_gib: int) -> list[str]:
    """One line for each user whose limit, in bytes, is absent (0) or above the cap."""
    return [
        f"/tmp quota of {name}: {f'{limit / GIB:.2f} GiB' if limit else 'no limit'}, "
        f"over the {cap_gib} GiB cap"
        for name, limit in limits.items()
        if not 0 < limit <= cap_gib * GIB
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "cap_gib", type=int, help="the most GiB of /tmp a user may hold"
    )
    cap_gib = parser.parse_args().cap_gib
    limits = {
        user.pw_name: hard_limit(user.pw_uid) for user in pwd.getpwall() if user.pw_uid
    }
    problems = over_cap(limits, cap_gib)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
