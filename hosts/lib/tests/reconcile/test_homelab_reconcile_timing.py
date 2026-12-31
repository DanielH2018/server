"""`hosts/lib/homelab-reconcile` says in the journal how long each slow action took.

Each test makes one stub command slow by rewriting its wrapper, so the time a line must report
comes from the test. Reconcile's stderr is its journal stream. A line counts when it names the
action and carries a duration such as `1.5s`, `1500ms` or `1.5 seconds`; word order is free.

Run: uv run pytest hosts/lib/tests/reconcile/test_homelab_reconcile_timing.py
"""

import fcntl
import json
import os
import re
import shlex
import signal
import subprocess
import time

import pytest
from _reconcile_arms import base, settled
from _reconcile_host import Node
from lib.proc_testing import write_exec

SLOW_SECONDS = 1.5
# Below the injected delay, because a whole-second log format rounds 1.5 down to 1.
AT_LEAST = 1.0
DURATION = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(ms|s|secs?|seconds?)\b")
SLOW_UNIT = "homelab-a-slow.service"


@pytest.fixture
def node(tmp_path) -> Node:
    return base(Node(tmp_path))


def before(node: Node, command: str, args: str, action: str) -> None:
    """Make `command` run the shell line `action` first when called with exactly `args`."""
    wrapper = node.bin / command
    stub = wrapper.rename(node.bin / f".{command}.stub")
    write_exec(
        wrapper,
        f'case "$*" in {shlex.quote(args)}) {action} ;; esac\n'
        f'exec {shlex.quote(str(stub))} "$@"\n',
    )


def seconds_on(line: str) -> list[float]:
    return [
        float(value) / 1000 if unit == "ms" else float(value)
        for value, unit in DURATION.findall(line)
    ]


def timed_lines(stderr: str, subject: str) -> list[str]:
    return [
        line for line in stderr.splitlines() if subject in line and seconds_on(line)
    ]


def longest(stderr: str, subject: str) -> float:
    """The longest duration on a line naming `subject`; fails when no such line exists."""
    lines = timed_lines(stderr, subject)
    assert lines, f"no line names {subject!r} with a duration:\n{stderr}"
    return max(seconds for line in lines for seconds in seconds_on(line))


def ship_slow_unit(node: Node) -> None:
    """Ship SLOW_UNIT active and run once, so the next run has a previous state."""
    node.unit(SLOW_UNIT, active="active")
    settled(node)


def change(node: Node) -> None:
    node.write_unit(SLOW_UNIT, "[Unit]\nDescription=changed\n")


def test_wait_for_apt_returns_once_the_lock_is_free_and_acts_on_nothing(node):
    # homelab-reconcile-wait.service runs this, so apt's post-invoke hooks spend its limit.
    argv, env = node.command()
    with node.lock.open("r+") as held:
        fcntl.lockf(held, fcntl.LOCK_EX)
        process = subprocess.Popen(
            [*argv, "--wait-for-apt"], env=env, stderr=subprocess.PIPE, text=True
        )
        node.wait_until_blocked(process)
        time.sleep(SLOW_SECONDS)

    _, stderr = process.communicate(timeout=60)

    assert process.returncode == 0
    assert longest(stderr, "wait for apt to release the dpkg lock") >= AT_LEAST
    assert not timed_lines(stderr, "wait for the dpkg lock")
    assert node.calls() == []
    assert not node.applied_path.exists()


def test_a_closed_stderr_does_not_make_a_clean_run_exit_non_zero(node):
    ship_slow_unit(node)
    change(node)
    before(node, "systemctl", f"restart {SLOW_UNIT}", f"sleep {SLOW_SECONDS}")
    # The unwritten timing line stays buffered, and the interpreter's shutdown flush exits 120.
    node.applied_path.write_text(json.dumps({**node.applied(), "result": {}}))
    argv, env = node.command()
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            argv, env=env, stdout=subprocess.DEVNULL, stderr=writer, timeout=60
        )
    finally:
        os.close(writer)

    assert result.returncode == 0
    assert node.applied()["result"].get("ok") is True


TIMING_LOG = "/var/log/pi-health/reconcile.log"


def _with_timing_log(env: dict[str, str]) -> dict[str, str]:
    return {**env, "HOMELAB_RECONCILE_TIMING_LOG": TIMING_LOG}


def test_a_killed_runs_timing_file_ends_on_the_action_it_was_in(node):
    ship_slow_unit(node)
    change(node)
    timing_file = node.root / TIMING_LOG.lstrip("/")
    timing_file.parent.mkdir(parents=True)
    before(
        node,
        "systemctl",
        f"restart {SLOW_UNIT}",
        # Past the 5 s after which reconcile names a command that is still running.
        "sleep 7; exit 1",
    )
    argv, env = node.command()
    process = subprocess.Popen(
        argv, env=_with_timing_log(env), stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    still_running = f"systemctl restart {SLOW_UNIT} still running"
    deadline = time.monotonic() + 30
    while not (timing_file.exists() and still_running in timing_file.read_text()):
        assert process.poll() is None, process.communicate()
        assert time.monotonic() < deadline, "reconcile never named the slow restart"
        time.sleep(0.01)

    process.send_signal(signal.SIGTERM)
    process.communicate(timeout=60)

    lines = timing_file.read_text().splitlines()
    assert still_running in lines[-1]
    # A timestamp leads, because homelab-log-forwarder takes each line's time from it.
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", lines[-1])


def test_a_timing_file_that_cannot_be_opened_leaves_the_run_and_the_journal_lines(
    node,
):
    ship_slow_unit(node)
    change(node)
    (node.root / TIMING_LOG.lstrip("/")).mkdir(parents=True)
    before(node, "systemctl", f"restart {SLOW_UNIT}", f"sleep {SLOW_SECONDS}")
    node.applied_path.write_text(json.dumps({**node.applied(), "result": {}}))
    argv, env = node.command()

    result = subprocess.run(
        argv, env=_with_timing_log(env), capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 0, result.stderr
    assert node.applied()["result"].get("ok") is True
    assert timed_lines(result.stderr, SLOW_UNIT)


def test_a_quick_command_leaves_no_timing_line(node):
    ship_slow_unit(node)
    change(node)
    argv, env = node.command()

    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert f"systemctl restart {SLOW_UNIT}" in node.calls()
    assert not timed_lines(result.stderr, "systemctl")
    assert "still running" not in result.stderr
