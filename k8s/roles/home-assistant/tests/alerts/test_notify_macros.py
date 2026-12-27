"""Unit tests for the away-hold macros in custom_templates/notify.jinja, and for the templates
that read the hold store they maintain."""

from fake_home import automation
from jinja_harness import render_macro, render_template

NOTIFY = "notify.jinja"
FLUSH = automation("alerts.yaml", "bedroom_flush_held_notifications")

HELD = {
    "window_advice": {"title": "Open a window?", "message": "Air's stale"},
    "update_digest": {"title": "2 updates", "message": "core, zigbee"},
}


def _route(away, alert_class, pierce=False, recovery=False):
    return render_macro(NOTIFY, "notify_route", away, alert_class, pierce, recovery)


def _store(held):
    return lambda entity_id, attribute: {
        ("sensor.bedroom_held_alerts", "held"): held
    }.get((entity_id, attribute))


def test_an_alert_that_cannot_wait_or_that_pierces_pushes_while_away():
    # The last two are an alert with no class and a misspelt one.
    for alert_class in ("power", "safety", "alert_chain", "away_only", "", "comfrot"):
        assert _route(True, alert_class) == "push"
    assert _route(True, "power", recovery=True) == "push"
    assert _route(True, "comfort", pierce=True) == "push"


def test_an_alert_that_can_wait_is_held_while_away():
    assert _route(True, "comfort") == "hold"
    assert _route(True, "upkeep") == "hold"


def test_nothing_is_held_at_home():
    assert _route(False, "comfort") == "push"
    assert _route(False, "comfort", recovery=True) == "push"


def test_a_recovery_while_away_cancels_the_held_alert():
    assert _route(True, "comfort", recovery=True) == "cancel"


def test_the_arrival_flush_runs_only_when_the_store_holds_an_alert():
    condition = FLUSH["condition"][0]["value_template"]
    for held, runs in ((HELD, "True"), ({}, "False"), (None, "False")):
        assert render_template(condition, state_attr=_store(held)) == runs


def test_the_arrival_flush_empties_the_store_only_after_its_push():
    steps = FLUSH["action"]
    push = next(i for i, step in enumerate(steps) if "service" in step)
    flushed = next(i for i, step in enumerate(steps) if "event" in step)
    assert steps[push]["service"].startswith("notify.")
    assert "continue_on_error" not in steps[push]
    assert flushed > push
