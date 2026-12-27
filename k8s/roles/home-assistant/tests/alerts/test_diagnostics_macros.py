"""Tests for the macros in custom_templates/diagnostics.jinja, and for the alert on our own errors."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fake_home import FakeHome, automation
from jinja_harness import render_macro

DIAG = "diagnostics.jinja"


def _scope(level, logger):
    return render_macro(DIAG, "error_in_scope", level, logger)


def test_error_in_scope_our_code_errors_alert():
    assert (
        _scope("ERROR", "homeassistant.components.automation.bedroom_presence_on")
        == "True"
    )
    assert (
        _scope("CRITICAL", "homeassistant.components.script.bedroom_apply_natural")
        == "True"
    )
    assert _scope("ERROR", "homeassistant.components.template") == "True"
    assert _scope("ERROR", "homeassistant.helpers.template") == "True"
    assert _scope("ERROR", "homeassistant.components.shell_command") == "True"


def test_error_in_scope_excludes_low_levels_and_third_party_loggers():
    assert _scope("WARNING", "homeassistant.components.automation.x") == "False"
    assert _scope("INFO", "homeassistant.components.automation.x") == "False"
    # The benign HACS noise class — an ERROR, but not our code.
    assert _scope("ERROR", "custom_components.adaptive_lighting.switch") == "False"
    assert _scope("ERROR", "homeassistant.components.dreo") == "False"


@pytest.mark.parametrize(
    ("logger", "alerts"),
    [
        ("homeassistant.components.automation.bedroom_presence_on", True),
        ("homeassistant.components.automation.ha_runtime_error_alert", False),
        ("homeassistant.components.script.bedroom_notify", False),
    ],
)
def test_the_error_alert_runs_for_no_error_of_its_own_path(logger, alerts):
    home = FakeHome(datetime(2026, 12, 21, 12, tzinfo=UTC))
    error = SimpleNamespace(level="ERROR", name=logger, message=["it broke"])
    alert = automation("system.yaml", "ha_runtime_error_alert")
    ran = home.run_automation(alert, event=SimpleNamespace(data=error))
    assert ran is alerts
    assert [name for name, _ in home.calls] == ["script.bedroom_notify"] * alerts


ALARM = 1793793600.0


def _overdue(alarm_ts, now_ts):
    return render_macro(DIAG, "alarm_overdue_hours", alarm_ts, now_ts)


def test_alarm_overdue_hours_counts_hours_past_the_alarm():
    assert _overdue(ALARM, ALARM + 37 * 3600) == "37.0"
    assert _overdue(ALARM, ALARM + 90) == "0.0"
    assert _overdue(None, ALARM) == "0"


@pytest.mark.parametrize(
    ("state", "held", "on"),
    [
        ("on", False, True),
        ("off", True, False),
        ("unavailable", True, True),
        ("unavailable", False, False),
        ("unknown", True, True),
    ],
)
def test_on_or_held_keeps_its_state_only_without_a_reading(state, held, on):
    assert render_macro(DIAG, "on_or_held", state, held) == str(on)


@pytest.mark.parametrize(
    ("present", "person", "away_s", "held", "counts"),
    [
        (True, "not_home", 301, False, True),
        (True, "not_home", 300, False, False),
        (True, "not_home", -60, False, False),
        (True, "Work", -60, True, True),
        (False, "not_home", 301, True, False),
        (True, "home", 301, True, False),
        (True, "unknown", 301, True, False),
        (True, "unavailable", 301, True, False),
    ],
)
def test_presence_while_away_counts_one_that_began_after_five_minutes_away(
    present, person, away_s, held, counts
):
    macro = render_macro(DIAG, "presence_while_away", present, person, away_s, held)
    assert macro == str(counts)


@pytest.mark.parametrize("held", [False, True])
def test_a_reading_inside_the_band_neither_starts_nor_ends_an_alert(held):
    upper = render_macro(DIAG, "threshold_held", False, 1050, 1000, None, 100, held)
    lower = render_macro(DIAG, "threshold_held", False, -1050, None, -1000, 100, held)
    assert (upper, lower) == (str(held), str(held))
