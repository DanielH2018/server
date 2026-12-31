"""The path root, the logger and the command runners every reconcile module shares."""

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TextIO, TypeVar

# HOMELAB_ROOT prefixes every path reconcile reads or writes. Only the tests set it.
ROOT = Path(os.environ.get("HOMELAB_ROOT", "/"))
T = TypeVar("T")


# Without a priority journald files a line at the unit's default, so `journalctl -p err` finds no
# failure.
ERR = 3
WARNING = 4

# A call still running after this long is named while it runs.
STILL_RUNNING_S = 5.0
# A call that returns sooner than this is not logged.
SLOW_S = 1.0


def _is_journal(stream: TextIO) -> bool:
    """Whether `stream` is the journal stream systemd connected, per `JOURNAL_STREAM`."""
    try:
        dev, ino = os.environ["JOURNAL_STREAM"].split(":")
        st = os.fstat(stream.fileno())
        return (st.st_dev, st.st_ino) == (int(dev), int(ino))
    except KeyError, ValueError, OSError, AttributeError:
        return False


def log(
    message: str,
    level: int | None = None,
    *,
    tag: str = "homelab-reconcile",
    stream: TextIO | None = None,
) -> None:
    """Print `<tag>: <message>` to stderr, each line prefixed `<level>` on the journal.

    A copy of host_lib's `log`. The root installer of every host must not depend on a shared
    module that other programs change, so reconcile imports no host_lib. It writes the same
    prefix rule, so a terminal or a test never sees `<3>`. Every host package ships the
    reconcile component, so homelab-secrets imports this module from /usr/lib/homelab too.
    """
    out = sys.stderr if stream is None else stream
    text = f"{tag}: {message}"
    if level is not None and _is_journal(out):
        text = "\n".join(f"<{level}>{line}" for line in text.split("\n"))
    print(text, file=out, flush=True)


def under_root(path: Path) -> Path:
    return ROOT / path.relative_to("/")


def _timing_file() -> Path | None:
    named = os.environ.get("HOMELAB_RECONCILE_TIMING_LOG")
    return under_root(Path(named)) if named else None


# A host whose journal no agent can read names a file for a copy of the timing lines.
TIMING_FILE = _timing_file()


def _log_timing(message: str) -> None:
    try:
        log(message)
    except OSError:
        # The unwritten text stays buffered and the shutdown flush would exit 120; devnull drops it.
        sys.stderr = open(os.devnull, "w")
    if TIMING_FILE is None:
        return
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        with TIMING_FILE.open("a") as out:
            out.write(f"{stamp} {socket.gethostname()} homelab-reconcile: {message}\n")
    except OSError:
        pass


def timed(action: str, call: Callable[[], T]) -> T:
    """Return `call()`, logging `action` only when it takes longer than a moment.

    A call still running after STILL_RUNNING_S logs `<action> still running` while it runs.
    systemd's start timeout kills the run mid-call, so that line names the action a timed-out run
    was in. A call that took SLOW_S or more logs how long it took when it returns. Neither line
    carries a level, which stores it at the SyslogLevel=notice homelab-reconcile.service sets.
    When TIMING_FILE is set, each line is also appended there and the file closed, so a killed
    run's last line lands too.
    """
    watch = threading.Timer(STILL_RUNNING_S, _log_timing, [f"{action} still running"])
    watch.daemon = True
    started = time.monotonic()
    watch.start()
    try:
        result = call()
    finally:
        watch.cancel()
        # A line being written lands before the `took` line below.
        watch.join()
    took = time.monotonic() - started
    if took >= SLOW_S:
        _log_timing(f"{action} took {took:.1f}s")
    return result


def run(*argv: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    """Run a command to completion and time it in the journal; never put a secret in `argv`."""

    def call() -> subprocess.CompletedProcess:
        try:
            return subprocess.run(argv, input=stdin, capture_output=True, text=True)
        except OSError as exc:
            return subprocess.CompletedProcess(argv, 127, "", str(exc))

    return timed(" ".join(argv), call)


def systemctl(*args: str) -> subprocess.CompletedProcess:
    return run("systemctl", *args)
