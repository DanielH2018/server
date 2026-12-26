"""The test slots: the memory rule, the queue, and who counts as already holding one.

Each holder is a real process, because a slot belongs to a process and its descendants.

Run: uv run pytest scripts/lib/tests/utils/test_run_slots.py
"""

import fcntl
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from lib import flock, run_slots
from lib.proc_testing import fake_bin, run

PLENTY = 9 * 1024**3
SHORT = 7 * 1024**3
SCRIPTS = Path(run_slots.__file__).resolve().parents[1]

# argv: MemAvailable in bytes. Holds a slot until its stdin closes.
_HOLD = """import sys
from lib import run_slots
say = lambda line: print(line, flush=True)
with run_slots.hold(say, available=lambda: int(sys.argv[1]), sleep=lambda s: __import__("time").sleep(0.05)):
    print("held", flush=True)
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

    def _start(available: int) -> subprocess.Popen[str]:
        proc = subprocess.Popen(
            [sys.executable, "-c", _HOLD, str(available)],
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
    first, second = start(PLENTY), start(PLENTY)
    assert (_line(first), _line(second)) == ("held", "held")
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


def test_a_wait_that_memory_did_not_cause_does_not_name_memory(slot_env, tmp_path):
    """Both holders can end between the refused try and the read that names them.

    A shared lock stands in for them: it refuses the try, and the read names no holder.
    """
    held = [(tmp_path / name).open("w") for name in run_slots.SLOT_NAMES]
    for file in held:
        fcntl.flock(file, fcntl.LOCK_SH)
    said = []

    def end_the_holders(_: float) -> None:
        for file in held:
            file.close()

    with run_slots.hold(said.append, lambda: PLENTY, end_the_holders):
        pass
    assert said[0] == "waiting for a test slot (held by a run that just ended)"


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


def test_a_wait_under_a_git_command_that_hides_its_hooks_output_is_still_printed(
    start, slot_env, tmp_path
):
    """prek hides a hook's output, so only the `git` process's own stderr shows the wait."""
    first = start(SHORT)
    assert _line(first) == "held"
    hook = tmp_path / "hook.py"
    hook.write_text(
        "from lib import run_slots\n"
        f"with run_slots.hold(available=lambda: {SHORT}): pass\n"
    )
    stubs = fake_bin(
        tmp_path / "bin",
        git=f"#!{sys.executable}\nimport subprocess\n"
        f"hide = {{'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}}\n"
        f"subprocess.run([{sys.executable!r}, {str(hook)!r}], check=True, **hide)\n",
    )
    shown = tmp_path / "shown"
    with shown.open("w") as stderr:
        commit = subprocess.Popen([str(stubs / "git")], env=slot_env, stderr=stderr)
    try:
        deadline = time.monotonic() + 30
        while "waiting for a test slot (" not in shown.read_text():
            assert time.monotonic() < deadline, "the wait never reached git's stderr"
            time.sleep(0.05)
        first.kill()
        assert commit.wait(timeout=30) == 0
    finally:
        commit.kill()
        commit.wait(timeout=30)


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
