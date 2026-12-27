"""A Claude Code session that ends on an API error can start its own Discord page (#6021).

The claude-code host component ships `claude-stop-alert@.service` and the polkit rule
(`hosts/components/claude-code/templates/50-claude-stop-alert.rules.j2`) that lets the session
accounts start it. The dotfiles StopFailure hook starts it with
the error cause as the instance, so the rule must admit that alphabet and the message must speak
about a session, not a fan-out batch.

Run: uv run pytest hosts/tests/claude_code/test_claude_stop_alert.py
"""

import re

import pytest
from _setup_render import render_component_text

RULE = "50-claude-stop-alert.rules.j2"


def rule() -> str:
    return render_component_text("claude-code", RULE)


def rule_pattern(rendered: str) -> re.Pattern:
    found = re.search(r"if \(!/(.+?)/\.test\(action\.lookup\(\"unit\"\)\)\)", rendered)
    assert found, "the rule no longer tests the unit name"
    return re.compile(found.group(1))


@pytest.mark.parametrize(
    "cause", ["rate_limit", "server_error", "authentication_failed", "unknown", "x9"]
)
def test_the_rule_admits_a_page_for_every_cause_the_hook_writes(cause) -> None:
    assert rule_pattern(rule()).search(f"claude-stop-alert@{cause}.service")


@pytest.mark.parametrize(
    "name",
    [
        "claude-stop-alert@.service",
        "claude-stop-alert@Rate_Limit.service",
        "claude-stop-alert@rate-limit.service",
        "claude-stop-alert@rate_limit:failed.service",
        "claude-stop-alert@rate_limit.service.d",
        "claude-stop-alert.service",
        "fanout-alert@fanout-4602:failed.service",
        "homelab-claude-land@3633.service",
    ],
)
def test_the_rule_refuses_any_other_unit(name) -> None:
    assert not rule_pattern(rule()).search(name)
