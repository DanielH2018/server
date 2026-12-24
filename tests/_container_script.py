"""Run a container's rendered command as a process, for a test that signals or watches it."""

import os
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

# Bounds each wait, loose enough for a loaded host.
DEADLINE = 15


def wait_until(met: Callable[[], bool], what: str) -> None:
    """Poll `met` until it is true, and fail naming `what` after `DEADLINE` seconds."""
    deadline = time.monotonic() + DEADLINE
    while not met():
        assert time.monotonic() < deadline, f"timed out waiting until {what}"
        time.sleep(0.05)


@contextmanager
def running(command: list[str], out: Path) -> Iterator[subprocess.Popen]:
    """Run `command` in a process group of its own, both streams to `out`, and kill the group on exit."""
    with out.open("w") as stream:
        proc = subprocess.Popen(
            command, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
        )
    try:
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
