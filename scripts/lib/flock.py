"""Advisory locks on files that several users and processes share.

The landing locks (`deploy_tools/land_lib/turn.py`) and the test slots (`run_slots.py`) take
theirs here. The landing also sends the source of these functions to another host, where each may
name only `os`, `fcntl` and one another.
"""

import fcntl
import os


def lock_file(path: str, wait: bool = False) -> int | None:
    """Open the file at `path`, creating it if need be, and lock it.

    With `wait` it blocks while another process holds the lock. The kernel serves such waiters
    in the order they came, and drops one that dies.

    The lock needs only a read-only descriptor, so a process run by one user can lock a file
    that another user's process created.

    Returns:
        The locked descriptor, or None while another process holds the lock. Never None with
        `wait`.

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
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except OSError as exc:
        os.close(fd)
        if isinstance(exc, BlockingIOError):
            return None
        raise
    return fd


def lock_below(paths: list[str], cap: int) -> int | None:
    """Lock one free file of `paths` while others hold fewer than `cap` of them.

    It locks free files until those left are fewer than `cap`, which bounds what others hold,
    then keeps the first and closes the rest. It locks no more than that, and stops at the
    `cap`th file it finds held, because a file it locks only to count refuses any other process
    that tries at that moment.

    Returns:
        The locked descriptor, or None while others hold `cap` or more of the files.

    Raises:
        OSError: A file it tried can be neither opened nor created.
    """
    fds = []
    held = 0
    proof = max(1, len(paths) - cap + 1)
    try:
        for path in paths:
            if len(fds) == proof or held >= cap:
                break
            fd = lock_file(path)
            if fd is None:
                held += 1
            else:
                fds.append(fd)
    except OSError:
        for fd in fds:
            os.close(fd)
        raise
    keep = fds[0] if len(fds) == proof else None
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
