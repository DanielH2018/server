"""The rsyslog filter drops Remote Control's status redraw and keeps its event lines.

The sample lines are daniel-box's `/var/log/syslog` text for `claude rc` on 2026-12-10, where
rsyslog writes ESC as `#033` and BEL as `#007`. Each one sits behind the same cursor escapes,
so only its content tells a redraw from an event.
"""

import re

import pytest
from _host_packages import shipped_text

FILTER_DEST = "/etc/rsyslog.d/49-homelab-info-filter.conf"
# Both hosts ship the same untemplated file; test_journald_syslog_forwarding holds the listing.
HOST = "daniel-server"

REDRAW = (
    " #033[8A#033[J·✔︎· Connected · server",
    " #033[7A#033[J·✔︎· Ready · server",
    " ·|· Connecting · server · master",
    "     Capacity: 1/10 · New sessions will be created in an isolated worktree",
    "     #033]8;;https://claude.ai/code/session_01U9VNvotr9wgmXGD7Lgy3c8?from=cli#007"
    "When I'm using jellyfin on the des…#033]8;;#007",
    "     #033]8;;https://claude.ai/code/session_01U9VNvotr9wgmXGD7Lgy3c8?from=cli#007Attached#033]8;;#007",
    " Continue coding in the Claude mobile app or "
    "https://claude.ai/code?environment=env_01TqEK8LG2yDZUA1AifNmoCV",
    " Code anywhere with the Claude mobile app or "
    "https://claude.ai/code?environment=env_01TqEK8LG2yDZUA1AifNmoCV",
    " Or ask Claude to work in this folder from your projects on claude.ai",
    " space to show QR code · w to toggle spawn mode",
)
EVENTS = (
    " #033[8A#033[J[13:03:40] Session completed (10h 28m 46s) cse_01U9VNvoDzooJ9d3WKhVn6fd",
    " #033[7A#033[J[13:03:41] removed worktree "
    "/home/ubuntu/server/.claude/worktrees/bridge-cse_01U9VNvoDzooJ9d3WKhVn6fd",
    " #033[8A#033[J[23:07:32] Session failed: Process exited with error cse_01U9VNvotr9wgmXGD7Lgy3c8",
    " #033[7A#033[J[14:34:25] Environment preserved. "
    "Restart `claude remote-control` to reconnect existing sessions.",
)


def drops(program: str, msg: str) -> bool:
    """Whether the Remote Control rule in the shipped filter discards this message.

    The program name and every alternative's `contains` literals are read out of the rule, one
    alternative per line, so a literal changed or dropped in the file changes the verdict here.
    """
    text = shipped_text(HOST, FILTER_DEST)
    (rule,) = re.findall(
        r'^if \(\$programname == "(\w+)"\) and \((.*?)^\) then', text, re.S | re.M
    )
    name, body = rule
    alternatives = [
        re.findall(r'\$msg contains "([^"]*)"', line)
        for line in body.splitlines()
        if "$msg contains" in line
    ]
    return program == name and any(
        all(lit in msg for lit in alt) for alt in alternatives
    )


@pytest.mark.parametrize("msg", REDRAW)
def test_a_redraw_line_is_dropped(msg: str):
    assert drops("claude", msg), msg


@pytest.mark.parametrize("msg", EVENTS)
def test_an_event_line_still_lands(msg: str):
    assert not drops("claude", msg), msg


def test_a_redraw_line_from_another_program_still_lands():
    assert not drops("sshd", REDRAW[0])
