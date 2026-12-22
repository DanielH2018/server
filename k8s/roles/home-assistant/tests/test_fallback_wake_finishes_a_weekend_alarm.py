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
    now: datetime,
    wake_start: str,
    last_wake: datetime,
    released: datetime = SATURDAY - timedelta(days=1),
    automation_id: str = "bedroom_fallback_wake",
    **states: str,
) -> tuple[str | None, dict]:
    """Run one per-minute tick: the branch that fires (None for no branch) and its variables."""
    automation = next(
        a for a in yaml.safe_load(AUTOMATIONS.read_text()) if a["id"] == automation_id
    )
    entity_states = {
        "person.daniel": states.get("person", "home"),
        "input_boolean.bedroom_manual_off": states.get("manual_off", "off"),
        "light.bedroom_lights": states.get("lights", "on"),
        "sensor.bedroom_wake_start": wake_start,
        "input_datetime.bedroom_last_wake": last_wake.strftime("%Y-%m-%d %H:%M:%S"),
    }
    attributes = {
        (
            "input_datetime.bedroom_last_wake",
            "timestamp",
        ): last_wake.timestamp(),
        (
            "input_datetime.bedroom_wake_released",
            "timestamp",
        ): released.timestamp(),
    }
    context = {
        "states": entity_states.__getitem__,
        "is_state": lambda e, s: entity_states[e] == s,
        "state_attr": lambda e, a: attributes[(e, a)],
        "as_datetime": datetime.fromisoformat,
        "now": lambda: now,
    }

    def holds(condition: str) -> bool:
        return _native(render_template(condition, **context)) is True

    variables_step, choose_step = automation["action"]
    variables = {}
    for name, template in variables_step["variables"].items():
        variables[name] = context[name] = _native(render_template(template, **context))
    for branch in choose_step["choose"]:
        conditions = branch["conditions"]
        if isinstance(conditions, str):
            conditions = [conditions]
        if all(holds(c) for c in conditions):
            services = [step["service"] for step in branch["sequence"]]
            if "adaptive_lighting.apply" in services:
                assert (
                    branch["sequence"][-1]["target"]["entity_id"]
                    == "input_datetime.bedroom_wake_released"
                ), "the release must end by stamping itself"
                return "release", variables
            if "input_datetime.set_datetime" in services:
                return "start", variables
            return "ramp", variables
    return None, variables


BOTH_AUTOMATIONS = pytest.mark.parametrize(
    ("automation_id", "wake_start"),
    [
        ("bedroom_wake_ramp", WAKE_START),
        ("bedroom_fallback_wake", WAKE_START + timedelta(days=2)),
    ],
)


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


@BOTH_AUTOMATIONS
def test_a_wake_is_released_to_adaptive_lighting_once(automation_id, wake_start):
    """A second release would take back a level set by hand after the first."""
    released = WAKE_START - timedelta(days=1)
    branches = []
    for minute in range(44, 91):
        now = WAKE_START + timedelta(minutes=minute)
        branch, _ = _tick(
            now, wake_start.isoformat(), WAKE_START, released, automation_id
        )
        branches.append(branch)
        if branch == "release":
            released = now
    assert branches == ["ramp", "release"] + [None] * 45


SHUT_GATES = pytest.mark.parametrize(
    "gate", [{"manual_off": "on"}, {"person": "not_home"}]
)


@BOTH_AUTOMATIONS
@SHUT_GATES
def test_a_lit_room_waits_for_its_gate(automation_id, wake_start, gate):
    now = WAKE_START + timedelta(minutes=45)
    args = (now, wake_start.isoformat(), WAKE_START, SATURDAY, automation_id)
    assert _tick(*args, **gate)[0] is None
    assert _tick(*args)[0] == "release"


@BOTH_AUTOMATIONS
@SHUT_GATES
def test_lights_off_at_the_ramp_end_keep_their_next_level(
    automation_id, wake_start, gate
):
    """The dark room is stamped at minute 45, so the turn-on at minute 60 is not taken back."""
    released = WAKE_START - timedelta(days=1)
    branches = {}
    for minute in range(30, 91):
        now = WAKE_START + timedelta(minutes=minute)
        states = {"lights": "off", **gate} if minute < 60 else {}
        branch, _ = _tick(
            now, wake_start.isoformat(), WAKE_START, released, automation_id, **states
        )
        if branch:
            branches[minute] = branch
        if branch == "release":
            released = now
    assert branches == {45: "release"}


@pytest.mark.parametrize("weekday", range(7))
def test_a_wake_with_no_alarm_starts_on_weekdays_only(weekday):
    five_am = MONDAY + timedelta(days=weekday, hours=5)
    branch, _ = _tick(five_am, "unavailable", five_am - timedelta(days=1))
    assert branch == ("start" if weekday < 5 else None)
