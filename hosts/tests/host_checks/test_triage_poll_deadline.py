"""The triage poll's rule repeats its producer's deadline, which follows the poll's period.

`ClaudeTriagePollNotReporting` holds the deadline as two literals, because no host package lists
that check. Every listed check's deadline reaches Prometheus as a series instead
(`test_expected_checks.py`).

Run: uv run pytest hosts/tests/host_checks/test_triage_poll_deadline.py
"""

import re

import pytest
from _helpers import K8S_ROLES
from _setup_render import render_component_text
from lib import yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "host-checks.yaml"


def rendered_deadline(overrides: dict | None = None) -> int:
    text = render_component_text(
        "claude-code", "claude-triage-poll.service.j2", overrides
    )
    [seconds] = re.findall(r"write_check_textfile claude-triage-poll .* (\d+)", text)
    return int(seconds)


def test_the_triage_polls_rule_carries_the_deadline_its_unit_writes():
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [expr] = [
        rule["expr"]
        for rule in doc["groups"][0]["rules"]
        if rule.get("alert") == "ClaudeTriagePollNotReporting"
    ]
    literals = re.findall(r"> (\d+)\b", expr)
    literals += re.findall(r"absent_over_time\([^)]*\[(\d+)s\]\)", expr)
    assert literals == [str(rendered_deadline())] * 2


def test_the_triage_polls_deadline_follows_its_period():
    assert rendered_deadline({"claude_code_triage_poll_interval": "30min"}) == 4020


def test_a_period_that_is_not_minutes_is_refused_not_rendered_with_a_guess():
    with pytest.raises(AssertionError, match="interval_not_minutes"):
        rendered_deadline({"claude_code_triage_poll_interval": "1h"})
