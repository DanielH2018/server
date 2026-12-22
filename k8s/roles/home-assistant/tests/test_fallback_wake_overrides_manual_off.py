"""The weekday fallback wake starts whatever bedroom_manual_off holds, and only its ramp honours it.

A manual_off gate on the start made a night that ended with manual_off on a night with no wake at
all. A mid-ramp "off" still has to stop the ramp.
"""

from datetime import datetime, timedelta, timezone

from fake_home import FakeHome, automation

MANUAL_OFF = "input_boolean.bedroom_manual_off"
FRIDAY_0510 = datetime(2026, 11, 13, 5, 10, tzinfo=timezone.utc)


def _started() -> FakeHome:
    home = FakeHome(FRIDAY_0510)
    home.states[MANUAL_OFF] = "on"
    assert home.run_automation(
        automation("wake-and-sleep.yaml", "bedroom_fallback_wake")
    )
    return home


def test_start_runs_with_manual_off_on_and_clears_it():
    home = _started()
    assert home.states[MANUAL_OFF] == "off"
    assert home.levels() == [1, 1, 1]


def test_ramp_stops_on_manual_off():
    ramp = automation("wake-and-sleep.yaml", "bedroom_wake_ramp")
    home = _started()
    home.now += timedelta(minutes=30)
    home.states[MANUAL_OFF] = "on"
    home.run_automation(ramp)
    assert home.levels() == [1, 1, 1]
    home.states[MANUAL_OFF] = "off"
    home.run_automation(ramp)
    assert min(home.levels()) > 10
