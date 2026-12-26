"""Unit tests for the macros in custom_templates/diagnostics.jinja."""

import pytest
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


def test_error_in_scope_excludes_warnings_and_info():
    assert _scope("WARNING", "homeassistant.components.automation.x") == "False"
    assert _scope("INFO", "homeassistant.components.automation.x") == "False"


def test_error_in_scope_excludes_third_party_loggers():
    # The benign HACS noise class — an ERROR, but not our code.
    assert _scope("ERROR", "custom_components.adaptive_lighting.switch") == "False"
    assert _scope("ERROR", "homeassistant.components.dreo") == "False"


def test_error_in_scope_tolerates_missing_logger():
    assert _scope("ERROR", None) == "False"


ALARM = 1793793600.0


def _overdue(alarm_ts, now_ts):
    return render_macro(DIAG, "alarm_overdue_hours", alarm_ts, now_ts)


def test_alarm_overdue_hours_counts_hours_past_the_alarm():
    assert _overdue(ALARM, ALARM + 37 * 3600) == "37.0"
    assert _overdue(ALARM, ALARM + 90) == "0.0"


def test_alarm_overdue_hours_is_zero_for_a_future_or_current_alarm():
    assert _overdue(ALARM, ALARM - 3600) == "0"
    assert _overdue(ALARM, ALARM) == "0"


def test_alarm_overdue_hours_is_zero_without_an_alarm():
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


@pytest.mark.parametrize(
    ("crossed", "value", "held", "due"),
    [
        (True, 1101, False, True),
        (False, 1050, False, False),
        (False, 1050, True, True),
        (False, 899, True, False),
        (False, None, True, True),
        (False, None, False, False),
    ],
)
def test_threshold_held_ends_only_on_a_value_clear_of_the_band(
    crossed, value, held, due
):
    upper = render_macro(DIAG, "threshold_held", crossed, value, 1000, None, 100, held)
    assert upper == str(due)
    mirrored = None if value is None else -value
    lower = render_macro(
        DIAG, "threshold_held", crossed, mirrored, None, -1000, 100, held
    )
    assert lower == str(due)
