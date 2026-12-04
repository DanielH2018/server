"""The review pipeline's process boundary, and the reap that ends a test run it starts.

`run_process` is the one call every `claude`, `git` and `gh` invocation goes through.

`reaping` kills whatever a test run left running. The base check runs tests the implementer
wrote, and one of them could start `nohup sh -c 'sleep 120; ...' &` and have it write into the
worktree after the reviewer read it. While the block is open the pipeline is a child
subreaper, so an orphaned descendant reparents to it rather than to init, `setsid` or not,
and the block's exit kills each one.

DECIDED: every test run the pipeline starts is reaped, and nothing else.
The landing runs `land.sh --detach`, which double-forks so the landing outlives the call
(`land_lib/detach.py`). Under a subreaper the landing would reparent to the pipeline and be
killed. The implement and fix phases are not reaped: the implementer may leave a process on
purpose.

A process started outside this tree, such as through `systemd-run --user`, is not reached.
"""

import ctypes
import os
import signal
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from lib import gh_rate_limit
from lib.gh import gh

PR_SET_CHILD_SUBREAPER = 36

# One process boundary for claude, git and gh: argv and stdin in, the finished process out.
Runner = Callable[[list[str], str | None], subprocess.CompletedProcess]


def run_process(
    argv: list[str],
    stdin: str | None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> subprocess.CompletedProcess:
    """Run `argv` with `stdin` and return the finished process, whatever its exit code.

    A `gh` call runs through `lib.gh.gh`, so the session's quota ledger counts it and it never
    prompts. One GitHub refuses for its rate is waited out and run again
    (`lib.gh_rate_limit.retried`), because the phases read a failed `gh` read as an answer:
    an empty head reads as "the resume pushed nothing".

    Args:
        argv: the command.
        stdin: the text fed on stdin, or None.
        run: starts the process; tests pass a fake.
        sleep: sleeps through a rate-limit wait; tests pass a fake.
    """
    if argv[:1] != ["gh"]:
        return run(argv, input=stdin, capture_output=True, text=True, check=False)

    def once() -> subprocess.CompletedProcess:
        return gh(*argv[1:], check=False, timeout=None, input=stdin, run=run)

    return gh_rate_limit.retried(once, sleep, run=run)


def _set_subreaper(on: bool) -> None:
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, int(on), 0, 0, 0)


def _children() -> list[int]:
    me = str(os.getpid())
    found = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            # The command name can hold spaces and parentheses; the ppid follows the last ")".
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if fields and fields[1] == me:
            found.append(int(stat.parent.name))
    return found


def _reap_descendants() -> None:
    """SIGKILL and reap every child of this process, and every orphan that reparents to it."""
    for _ in range(100):
        children = _children()
        if not children:
            return
        for pid in children:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for pid in children:
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass


@contextmanager
def reaping() -> Generator[None]:
    """Kill every process started inside the block once it exits, orphans included.

    The caller must start no process inside the block that should outlive it. On exit this
    process is a subreaper no longer.
    """
    _set_subreaper(True)
    try:
        yield
    finally:
        _reap_descendants()
        _set_subreaper(False)
