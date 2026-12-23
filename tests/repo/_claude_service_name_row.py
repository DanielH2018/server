"""The census row that holds a Claude panel's selector to matching the desktop app too.

Claude Code reports as `claude-code` from the CLI and the SDK, and as `claude-code-desktop` from
the desktop app. A selector for the first name alone still returns data, so the panel looks
healthy while it leaves out every desktop session.
"""

import re

from _row_table import Census, Subject, lines_matching, tracked

_AI = "k8s/roles/observability/files/dashboards/AI"
_SELECTOR = re.compile(r'service[_.]name=~?\\"claude-code')

CLAUDE_PANELS_MATCH_THE_DESKTOP_APP = Census(
    name="claude-panels-match-the-desktop-app",
    reason=(
        "The desktop app reports as `claude-code-desktop`. A panel that selects "
        "`claude-code` exactly shows part of the spend, tool calls and errors as the whole. "
        'Select `service_name=~"claude-code.*"`.'
    ),
    files=lambda: tracked(f"{_AI}/*.json"),
    offence=lines_matching(re.compile(r'service[_.]name=~?\\"claude-code\\"')),
    red=(
        Subject("a.json", r'"expr": "sum(rate({service_name=\"claude-code\"}[5m]))"'),
        Subject("b.json", r'"query": "{resource.service.name=\"claude-code\"}"'),
    ),
    green=(Subject("c.json", r'"expr": "{service_name=~\"claude-code.*\"}"'),),
    must_find=frozenset(
        {
            f"{_AI}/claude-code-usage-observability.json",
            f"{_AI}/claude-code-pipeline-health-cost-by-host.json",
        }
    ),
    count=lambda subject: len(_SELECTOR.findall(subject.text)),
)
