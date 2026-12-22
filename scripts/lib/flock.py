"""Advisory locks on files that several users and processes share.

The landing locks (`deploy_tools/land_lib/turn.py`) and the test slots (`run_slots.py`) take
theirs here. The landing also sends the source of these functions to another host, where each may
name only `os`, `fcntl` and one another.
"""

import fcntl
import os


def lock_file(path: str) -> int | None:
    """Open the file at `path`, creating it if need be, and lock it without waiting.

    The lock needs only a read-only descriptor, so a process run by one user can lock a file
    that another user's process created.

    Returns:
        The locked descriptor, or None while another process holds the lock.

    Raises:
        OSError: The file can be neither opened nor created, or is a link.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.fchmod(fd, 0o644)  # a umask of 077 would lock every other user out
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if isinstance(exc, BlockingIOError):
            return None
        raise
    return fd


def lock_below(paths: list[str], cap: int) -> int | None:
    """Lock one free file of `paths` while others hold fewer than `cap` of them.

    It locks every free file before it counts, so no other process can take one in between,
    then keeps the first and closes the rest.

    Returns:
        The locked descriptor, or None while others hold `cap` or more of the files.

    Raises:
        OSError: A file can be neither opened nor created.
    """
    fds = []
    try:
        for path in paths:
            fd = lock_file(path)
            if fd is not None:
                fds.append(fd)
    except OSError:
        for fd in fds:
            os.close(fd)
        raise
    keep = fds[0] if fds and len(paths) - len(fds) < cap else None
    for fd in fds:
        if fd != keep:
            os.close(fd)
    return keep


def holder_pid(path: str) -> int | None:
    """The process that took the exclusive `flock` on `path`, or None when nobody holds it.

    It reads `/proc/locks` and takes no lock, so it cannot make another process's try fail.

    Raises:
        OSError: `/proc/locks` cannot be read, or `path` cannot be examined.
    """
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    want = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    with open("/proc/locks") as locks:
        for line in locks:
            words = line.split()
            if "FLOCK" in words and "WRITE" in words and "->" not in words:
                if want in words:
                    return int(words[4])
    return None
