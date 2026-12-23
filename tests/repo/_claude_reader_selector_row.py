"""The census row that holds a Python reader of Claude Code's Loki events to both service names."""

import re

from _row_table import Census, Subject, lines_matching, tracked

_SELECTOR = re.compile(r'service_name\s*=~?\s*"claude-code')

CLAUDE_READERS_MATCH_THE_DESKTOP_APP = Census(
    name="claude-readers-match-the-desktop-app",
    reason=(
        "The desktop app reports as `claude-code-desktop`. A query for `claude-code` exactly "
        "still returns data, so it reads as complete while it leaves out every desktop "
        "session. Use `lib.obs_api.CLAUDE_CODE_STREAM`."
    ),
    files=lambda: [
        rel
        for rel in tracked("scripts/*.py", "k8s/roles/homelab-mcp/files/*.py")
        if "/tests/" not in rel
    ],
    offence=lines_matching(re.compile(r'service_name\s*=~?\s*"claude-code"')),
    red=(
        Subject("a.py", "Q = '{service_name=\"claude-code\"}'\n"),
        Subject("b.py", "Q = '{service_name =~ \"claude-code\"} | x=`y`'\n"),
    ),
    green=(Subject("c.py", "Q = '{service_name=~\"claude-code.*\"}'\n"),),
    must_find=frozenset({"scripts/lib/obs_api.py"}),
    count=lambda subject: len(_SELECTOR.findall(subject.text)),
)
