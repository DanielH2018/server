"""bedroom_fallback_wake finishes a rung alarm's ramp on any day, and starts its own on weekdays only.

The watch moves next_alarm on within seconds of ringing, so sensor.bedroom_wake_start is dated a
later day and bedroom_wake_ramp stops at about 3%. A Monday-Friday gate over the whole automation
left the lights there every weekend (#12957).
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from jinja_harness import render_template

AUTOMATIONS = (
    Path(__file__).resolve().parent.parent
    / "files"
    / "automations"
    / "wake-and-sleep.yaml"
)
SATURDAY = datetime(2026, 12, 19, tzinfo=timezone.utc)
MONDAY = datetime(2026, 12, 14, tzinfo=timezone.utc)
WAKE_START = SATURDAY.replace(hour=6, minute=45)


def _native(rendered: str):
    """HA hands a rendered variable on as its native type, so "False" must not stay a string."""
    try:
        return ast.literal_eval(rendered)
    except ValueError, SyntaxError:
        return rendered


def _tick(
    now: datetime, wake_start: str, last_wake: datetime
) -> tuple[str | None, dict]:
    """Run one per-minute tick: the branch that fires (None for no branch) and its variables."""
    automation = next(
        a
        for a in yaml.safe_load(AUTOMATIONS.read_text())
        if a["id"] == "bedroom_fallback_wake"
    )
    entity_states = {
        "person.daniel": "home",
        "input_boolean.bedroom_manual_off": "off",
        "sensor.bedroom_wake_start": wake_start,
        "input_datetime.bedroom_last_wake": last_wake.strftime("%Y-%m-%d %H:%M:%S"),
    }
    attributes = {
        (
            "input_datetime.bedroom_last_wake",
            "timestamp",
        ): last_wake.timestamp(),
        ("switch.bedroom_adaptive_lighting_bedroom", "manual_control"): ["light.lamp"],
    }
    context = {
        "states": entity_states.__getitem__,
        "is_state": lambda e, s: entity_states[e] == s,
        "state_attr": lambda e, a: attributes[(e, a)],
        "as_datetime": datetime.fromisoformat,
        "now": lambda: now,
    }

    def holds(condition) -> bool:
        if isinstance(condition, dict) and condition["condition"] == "state":
            return entity_states[condition["entity_id"]] == condition["state"]
        template = (
            condition if isinstance(condition, str) else condition["value_template"]
        )
        return _native(render_template(template, **context)) is True

    if not all(holds(c) for c in automation["condition"]):
        return None, {}
    variables_step, choose_step = automation["action"]
    variables = {}
    for name, template in variables_step["variables"].items():
        variables[name] = context[name] = _native(render_template(template, **context))
    for branch in choose_step["choose"]:
        if all(holds(c) for c in branch["conditions"]):
            services = [step["service"] for step in branch["sequence"]]
            if "input_datetime.set_datetime" in services:
                return "start", variables
            if "adaptive_lighting.apply" in services:
                return "release", variables
            return "ramp", variables
    return None, variables


def test_a_saturday_alarm_ramps_on_and_releases_after_the_watch_moves_on():
    monday_alarm = (WAKE_START + timedelta(days=2)).isoformat()
    ticks = [
        _tick(WAKE_START + timedelta(minutes=m), monday_alarm, WAKE_START)
        for m in range(16, 46)
    ]
    assert [branch for branch, _ in ticks] == ["ramp"] * 29 + ["release"]
    levels = [variables["target"] for branch, variables in ticks if branch == "ramp"]
    assert levels == sorted(levels)
    assert levels[0] < 5 and levels[-1] > 90, levels


@pytest.mark.parametrize("weekday", range(7))
def test_a_wake_with_no_alarm_starts_on_weekdays_only(weekday):
    five_am = MONDAY + timedelta(days=weekday, hours=5)
    branch, _ = _tick(five_am, "unavailable", five_am - timedelta(days=1))
    assert branch == ("start" if weekday < 5 else None)
