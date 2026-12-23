"""The census row that holds each reader of Claude's Loki events to matching the desktop app too.

Claude Code reports as `claude-code` from the CLI and the SDK, and as `claude-code-desktop` from
the desktop app. A selector for the first name alone still returns data, so the reader looks
healthy while it leaves out every desktop session.
"""

import re

from _row_table import Census, Subject, lines_matching, tracked

_AI = "k8s/roles/observability/files/dashboards/AI"
_SELECTOR = r'service[_.]name\s*=~?\s*\\?"claude-code'


def _readers() -> list[str]:
    """The Claude boards, and every module but the tests that `scripts/` or a role holds."""
    modules = tracked("scripts/*.py", "k8s/roles/*.py")
    return [
        *tracked(f"{_AI}/*.json"),
        *(rel for rel in modules if "/tests/" not in rel),
    ]


CLAUDE_READERS_MATCH_THE_DESKTOP_APP = Census(
    name="claude-readers-match-the-desktop-app",
    reason=(
        "The desktop app reports as `claude-code-desktop`. A reader that selects "
        "`claude-code` exactly shows part of the spend, tool calls and errors as the whole. "
        'Select `service_name=~"claude-code.*"`, which `lib.obs_api.CLAUDE_CODE_STREAM` holds.'
    ),
    files=_readers,
    offence=lines_matching(re.compile(_SELECTOR + r'\\?"')),
    red=(
        Subject("a.json", r'"expr": "sum(rate({service_name=\"claude-code\"}[5m]))"'),
        Subject("b.json", r'"query": "{resource.service.name=\"claude-code\"}"'),
        Subject("c.py", """Q = '{service_name =~ "claude-code"} | event_name="x"'"""),
    ),
    green=(
        Subject("d.json", r'"expr": "{service_name=~\"claude-code.*\"}"'),
        Subject("e.py", """Q = '{service_name=~"claude-code.*"}'"""),
    ),
    must_find=frozenset(
        {
            f"{_AI}/claude-code-usage-observability.json",
            f"{_AI}/claude-code-pipeline-health-cost-by-host.json",
            "k8s/roles/airflow/files/dags/homelab_warehouse/claude_decisions.py",
            "scripts/lib/obs_api.py",
        }
    ),
    count=lambda subject: len(re.findall(_SELECTOR, subject.text)),
)
