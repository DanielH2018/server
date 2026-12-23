"""The Remote Control unit's stdout filter drops the status redraw and keeps the event lines.

The samples are `claude rc`'s lines on daniel-box on 2026-12-10, with the ESC and BEL bytes
rsyslog had printed as `#033` and `#007`. Each one sits behind the same cursor escapes, so only
its content tells a redraw from an event.

Run: uv run pytest hosts/tests/claude_code/test_claude_rc_drop_redraw.py
"""

import os
import signal
import subprocess
import sys

import pytest
from _setup_render import CLAUDE_CODE

SCRIPT = CLAUDE_CODE / "files" / "claude-rc-drop-redraw.sh"

REDRAW = (
    " \x1b[8A\x1b[J·✔︎· Connected · server",
    " \x1b[7A\x1b[J·✔︎· Ready · server",
    " ·|· Connecting · server · master",
    "     Capacity: 1/10 · New sessions will be created in an isolated worktree",
    "     \x1b]8;;https://claude.ai/code/session_01U9VNvotr9wgmXGD7Lgy3c8?from=cli\x07"
    "When I'm using jellyfin on the des…\x1b]8;;\x07",
    "     \x1b]8;;https://claude.ai/code/session_01U9VNvotr9wgmXGD7Lgy3c8?from=cli\x07"
    "Attached\x1b]8;;\x07",
    " Continue coding in the Claude mobile app or "
    "https://claude.ai/code?environment=env_01TqEK8LG2yDZUA1AifNmoCV",
    " Code anywhere with the Claude mobile app or "
    "https://claude.ai/code?environment=env_01TqEK8LG2yDZUA1AifNmoCV",
    " Or ask Claude to work in this folder from your projects on claude.ai",
    " space to show QR code · w to toggle spawn mode",
)
EVENTS = (
    " \x1b[8A\x1b[J[13:03:40] Session completed (10h 28m 46s) cse_01U9VNvoDzooJ9d3WKhVn6fd",
    " \x1b[7A\x1b[J[13:03:41] removed worktree "
    "/home/ubuntu/server/.claude/worktrees/bridge-cse_01U9VNvoDzooJ9d3WKhVn6fd",
    " \x1b[8A\x1b[J[23:07:32] Session failed: Process exited with error cse_01U9VNvotr9wgmXGD7Lgy3c8",
    " \x1b[7A\x1b[J[14:34:25] Environment preserved. "
    "Restart `claude remote-control` to reconnect existing sessions.",
)


def run_filtered(stdout: str, stderr: str = "", exit_code: int = 0) -> tuple[str, int]:
    """What the unit's journal stream receives from a command that writes these, and its exit.

    The command is Python writing `stdout` and `stderr` as UTF-8, so the filter sees the bytes
    `claude rc` writes; the result is the filter's combined stdout and the command's status.
    """
    child = (
        "import sys;"
        "sys.stdout.buffer.write(sys.argv[1].encode());"
        "sys.stderr.buffer.write(sys.argv[2].encode());"
        "sys.exit(int(sys.argv[3]))"
    )
    done = subprocess.run(
        [SCRIPT, sys.executable, "-c", child, stdout, stderr, str(exit_code)],
        capture_output=True,
        check=False,
        timeout=30,
    )
    return done.stdout.decode(), done.returncode


@pytest.mark.parametrize("line", REDRAW)
def test_a_redraw_line_is_dropped(line: str):
    assert run_filtered(line + "\n") == ("", 0)


def test_the_event_lines_pass_byte_for_byte_between_redraws():
    events = (EVENTS * 3)[: len(REDRAW)]
    mixed = [line for pair in zip(REDRAW, events, strict=True) for line in pair]
    out, _ = run_filtered("\n".join(mixed) + "\n")
    assert out.splitlines() == [line for line in mixed if line in EVENTS]


def test_a_redraw_on_stderr_is_dropped_and_an_error_still_lands():
    out, _ = run_filtered("", REDRAW[0] + "\nError: You must be logged in\n")
    assert out == "Error: You must be logged in\n"


def test_the_commands_exit_status_reaches_systemd():
    assert run_filtered("", exit_code=3)[1] == 3


def test_the_shutdown_event_lands_when_systemd_terminates_the_whole_unit():
    """A stop sends SIGTERM to every process in the cgroup, so the filter must outlive claude."""
    # A handler would race the wait: a signal between the last bytecode check and a sleep's
    # syscall runs its handler only once the sleep ends. A blocked one stays pending.
    child = (
        "import os, signal, time\n"
        "signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})\n"
        "os.write(1, b'up\\n')\n"
        "signal.sigwait({signal.SIGTERM})\n"
        "time.sleep(0.5)\n"
        f"os.write(1, {(EVENTS[3] + chr(10)).encode()!r})\n"
    )
    with subprocess.Popen(
        [SCRIPT, sys.executable, "-c", child],
        stdout=subprocess.PIPE,
        start_new_session=True,
    ) as wrapper:
        try:
            assert wrapper.stdout is not None
            assert wrapper.stdout.readline() == b"up\n"
            os.killpg(wrapper.pid, signal.SIGTERM)
            out, _ = wrapper.communicate(timeout=30)
        except BaseException:
            os.killpg(wrapper.pid, signal.SIGKILL)
            raise
    assert out.decode() == EVENTS[3] + "\n"
