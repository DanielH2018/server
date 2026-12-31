"""The test slots: the memory rule, the queue, and who counts as already holding one.

Each holder is a real process, because a slot belongs to a process and its descendants.

Run: uv run pytest scripts/lib/tests/utils/test_run_slots.py
"""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from lib import flock, run_slots
from lib.proc_testing import run

PLENTY = 9 * 1024**3
SHORT = 7 * 1024**3
LOCKS = Path("/proc/locks")
SCRIPTS = Path(run_slots.__file__).resolve().parents[1]

# argv: MemAvailable in bytes. Holds a slot until its stdin closes.
_HOLD = """import sys
from lib import run_slots
say = lambda line: print(line, flush=True)
with run_slots.hold(say, available=lambda: int(sys.argv[1]), sleep=lambda s: __import__("time").sleep(0.05)):
    print("held", flush=True)
    sys.stdin.read()
"""

# A run from a checkout that knows no line: it locks a slot's file and never the line's.
_HOLD_OUT_OF_LINE = """import sys
from lib import flock, run_slots
fd = flock.lock_file(str(run_slots.slot_dir() / run_slots.SLOT_NAMES[0]))
print("held" if fd is not None else "busy", flush=True)
sys.stdin.read()
"""

# argv: MemAvailable in bytes, then how many more generations to start under this one.
_NESTED = """import subprocess, sys
from lib import run_slots
with run_slots.hold(print, available=lambda: int(sys.argv[1])):
    left = int(sys.argv[2])
    if left:
        subprocess.run([sys.executable, "-c", sys.argv[3], sys.argv[1], str(left - 1), sys.argv[3]], check=True)
    print("ran", flush=True)
"""

# Prints how a child in a busy loop ended, then whether the holder's own limit is back. The loop
# ends by itself, so a missing limit leaves no process behind.
_STUCK_CHILD = """import resource, subprocess, sys
from lib import run_slots
run_slots.CPU_LIMIT_S = 1
loop = "import time\\nend = time.monotonic() + 15\\nwhile time.monotonic() < end: pass"
before = resource.getrlimit(resource.RLIMIT_CPU)
with run_slots.hold(print, available=lambda: 0):
    print(subprocess.run([sys.executable, "-c", loop], check=False).returncode)
print(resource.getrlimit(resource.RLIMIT_CPU) == before)
"""


@pytest.fixture
def slot_env(tmp_path, monkeypatch) -> dict[str, str]:
    monkeypatch.setenv(run_slots.DIR_ENV, str(tmp_path))
    return {**os.environ, "PYTHONPATH": str(SCRIPTS)}


@pytest.fixture
def start(slot_env):
    """Start a holder with the given MemAvailable; each is ended after the test."""
    started: list[subprocess.Popen[str]] = []

    def _start(available: int, program: str = _HOLD) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, "-c", program, str(available)],
            env=slot_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(proc)
        return proc

    yield _start
    for proc in started:
        proc.kill()
        proc.communicate(timeout=30)


def _line(proc: subprocess.Popen[str]) -> str:
    assert proc.stdout
    return proc.stdout.readline().strip()


def test_two_runs_hold_slots_while_memory_is_plentiful_and_a_third_waits(start):
    first = start(PLENTY)
    assert _line(first) == "held"
    second = start(PLENTY)
    assert _line(second) == "held"
    third = start(PLENTY)
    waiting = _line(third)
    assert waiting.startswith("waiting for a test slot (held by pid ")
    assert str(first.pid) in waiting and str(second.pid) in waiting


class _RivalAfterEachTry(list[str]):
    """Slot paths that let another run try for a slot after each file a take tried."""

    def __init__(self, paths: list[str]):
        super().__init__(paths)
        self.rivals_served: list[bool] = []

    def __iter__(self) -> Iterator[str]:
        for path in list(super().__iter__()):
            yield path
            taken = flock.lock_below(self[:], 2)
            self.rivals_served.append(taken is not None)
            if taken is not None:
                os.close(taken)


@pytest.mark.parametrize(
    ("first_is_held", "cap"),
    [
        pytest.param(False, 2, id="a take that gets a slot"),
        pytest.param(True, 1, id="a poll that is refused one"),
    ],
)
def test_a_try_never_refuses_a_slot_to_a_run_that_tries_during_it(
    tmp_path, first_is_held, cap
):
    paths = _RivalAfterEachTry([str(tmp_path / n) for n in run_slots.SLOT_NAMES])
    holder = flock.lock_file(paths[0]) if first_is_held else None
    mine = flock.lock_below(paths, cap)
    for fd in (mine, holder):
        if fd is not None:
            os.close(fd)
    assert (mine is None) == first_is_held
    assert paths.rivals_served and all(paths.rivals_served)


def test_the_second_slot_stays_shut_below_the_memory_floor(start):
    first = start(SHORT)
    assert _line(first) == "held"
    second = start(SHORT)
    assert "the second opens at 8 GiB of MemAvailable" in _line(second)


def test_a_killed_holder_frees_its_slot_for_the_run_that_waits(start):
    first = start(SHORT)
    assert _line(first) == "held"
    second = start(SHORT)
    assert _line(second).startswith("waiting")
    first.send_signal(signal.SIGKILL)
    assert _line(second).startswith("got a test slot after ")
    assert _line(second) == "held"


def _soon[T](read: Callable[[], T]) -> T:
    """What `read` returns once that is true, or its last answer after 20 s."""
    end = time.monotonic() + 20
    while not (answer := read()) and time.monotonic() < end:
        time.sleep(0.02)
    return answer


def _wait_in_line(start, count: int) -> list[subprocess.Popen[str]]:
    """Start `count` waiters, each only once the kernel lists the one before it."""
    waiters = []
    for _ in range(count):
        waiter = start(SHORT)
        assert _line(waiter).startswith("waiting")
        assert _soon(lambda pid=waiter.pid: f" {pid} " in LOCKS.read_text())
        waiters.append(waiter)
    return waiters


def _holder_after(ended: subprocess.Popen[str], directory: Path) -> int:
    """End the run that holds the one open slot, and name the run that gets it."""
    ended.kill()
    ended.wait(timeout=30)
    return _soon(lambda: run_slots.holders(directory))[0].pid


def test_runs_get_a_slot_in_the_order_they_came(start, tmp_path):
    holder = start(SHORT)
    assert _line(holder) == "held"
    for waiter in _wait_in_line(start, 4):
        assert _holder_after(holder, tmp_path) == waiter.pid
        holder = waiter


@pytest.mark.parametrize("dies", [0, 1], ids=["the first in line", "one behind it"])
def test_a_waiter_that_dies_does_not_block_the_ones_behind_it(start, tmp_path, dies):
    holder = start(SHORT)
    assert _line(holder) == "held"
    waiters = _wait_in_line(start, 3)
    dead = waiters.pop(dies)
    dead.kill()
    dead.wait(timeout=30)
    for waiter in waiters:
        assert _holder_after(holder, tmp_path) == waiter.pid
        holder = waiter


def test_a_run_that_knows_no_line_delays_a_waiter_only_while_it_holds_a_slot(
    start, tmp_path
):
    older = start(SHORT, _HOLD_OUT_OF_LINE)
    assert _line(older) == "held"
    first, second = _wait_in_line(start, 2)
    assert _holder_after(older, tmp_path) == first.pid
    assert _holder_after(first, tmp_path) == second.pid


def test_a_child_stuck_in_a_loop_is_ended_while_a_slot_is_held(slot_env):
    """The holder lifts its own limit when it lets the slot go."""
    done = run([sys.executable, "-c", _STUCK_CHILD], env=slot_env, timeout=30)
    assert done.stdout.split() == [str(-signal.SIGXCPU), "True"], done.stderr


def test_a_run_started_under_a_holder_takes_no_slot_of_its_own(slot_env):
    """With one slot open, a grandchild that asked for its own would wait for ever."""
    done = run(
        [sys.executable, "-c", _NESTED, str(SHORT), "2", _NESTED],
        env=slot_env,
        timeout=30,
    )
    assert done.stdout.split() == ["ran", "ran", "ran"], done.stderr


def test_another_host_has_no_bound(monkeypatch):
    monkeypatch.delenv(run_slots.DIR_ENV, raising=False)
    assert run_slots.slot_dir("runner-1") is None
    assert run_slots.slot_dir("daniel-box") == Path("/run/lock")


def test_an_unusable_slot_directory_lets_the_run_go_on_and_says_so(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(run_slots.DIR_ENV, str(tmp_path / "absent"))
    said = []
    with run_slots.hold(said.append) as waited:
        assert waited == 0.0
    assert len(said) == 1 and said[0].startswith("no test slot taken")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MemTotal: 9 kB\nMemAvailable:    2048 kB\n", 2048 * 1024),
        ("MemTotal: 9 kB\n", 0),
    ],
)
def test_memory_reads_in_bytes_and_as_none_when_the_line_is_missing(
    tmp_path, text, expected
):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(text)
    assert run_slots.mem_available(meminfo) == expected
