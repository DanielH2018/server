"""Every row that alerts in bedroom_threshold_alert does so once and recovers once, whatever interrupts it."""

from collections.abc import Callable

import pytest
from home_sim import STARTUP_SECONDS, HomeSim, seconds, templates, thresholds

ROWS = thresholds()
SILENT = ("binary_sensor.bedroom_co2_high", "binary_sensor.bedroom_voc_high")
ALERTING = [threshold for threshold in ROWS if threshold not in SILENT]
HOUR = 3600
SETTLE = 6 * 60


def _clear_of_every_threshold_on(source: str) -> str:
    rows = [row for row in ROWS.values() if row["entity_id"] == source]
    lowest = max((row["lower"] for row in rows if "lower" in row), default=0)
    highest = min((row["upper"] for row in rows if "upper" in row), default=100)
    return str((lowest + highest) / 2)


class Row:
    """One threshold, its source sensor, and a simulated home whose reading starts clear."""

    def __init__(self, threshold: str):
        config = ROWS[threshold]
        self.source = config["entity_id"]
        self.tag = f"threshold_alert_{threshold}"
        bound = config.get("upper", config.get("lower"))
        away = 1 if "upper" in config else -1
        self.bad = str(bound + away * (config["hysteresis"] + 1))
        self.in_band = str(bound)
        self.clear = _clear_of_every_threshold_on(self.source)
        self.home = HomeSim(
            {self.source: self.clear},
            automations=("bedroom_threshold_alert",),
            sensors=tuple(
                f"{t}_held" for t in ROWS if ROWS[t]["entity_id"] == self.source
            ),
        )
        self.home.advance(SETTLE)

    def read(self, value: str, then: int = SETTLE) -> None:
        self.home.set(self.source, value)
        self.home.advance(then)

    def restart(self, value: str) -> None:
        self.home.restart({self.source: value})
        self.home.advance(SETTLE)

    def alerts(self) -> int:
        return sum(push["tag"] == self.tag for push in self.home.pushes())

    def recoveries(self) -> int:
        pushed = sum(p["tag"] == self.tag for p in self.home.pushes(recovery=True))
        dismissed = sum(
            service == "persistent_notification.dismiss"
            and data["notification_id"] == self.tag
            for service, data in self.home.calls
        )
        return pushed + dismissed


def _crossed_while_down(row: Row) -> None:
    row.restart(row.bad)


def _crossed_before_the_source_loads(row: Row) -> None:
    row.restart("unavailable")
    row.read(row.bad)


def _restarted_inside_the_hold(row: Row) -> None:
    row.read(row.bad, then=10)
    row.restart(row.bad)


def _crossed_during_a_dropout(row: Row) -> None:
    row.read("unavailable", then=HOUR)
    row.read(row.bad)


def _restarted_after_the_alert(row: Row) -> None:
    row.read(row.bad)
    row.restart(row.bad)


def _dropped_out_after_the_alert(row: Row) -> None:
    row.read(row.bad)
    row.read("unavailable", then=HOUR)
    row.read(row.bad)


def _restarted_into_the_band_after_the_alert(row: Row) -> None:
    row.read(row.bad)
    row.restart(row.in_band)
    row.read(row.bad)


@pytest.mark.parametrize("threshold", ALERTING)
@pytest.mark.parametrize(
    "interrupt",
    [
        _crossed_while_down,
        _crossed_before_the_source_loads,
        _restarted_inside_the_hold,
        _crossed_during_a_dropout,
        _restarted_after_the_alert,
        _dropped_out_after_the_alert,
        _restarted_into_the_band_after_the_alert,
    ],
    ids=lambda f: f.__name__.strip("_"),
)
def test_a_row_alerts_once_and_recovers_once(
    threshold: str, interrupt: Callable[[Row], None]
):
    row = Row(threshold)
    interrupt(row)
    assert (row.alerts(), row.recoveries()) == (1, 0)
    row.read(row.clear)
    assert (row.alerts(), row.recoveries()) == (1, 1)


@pytest.mark.parametrize("threshold", ALERTING)
def test_a_reading_that_cleared_while_ha_was_down_still_recovers(threshold: str):
    row = Row(threshold)
    row.read(row.bad)
    row.restart(row.clear)
    assert (row.alerts(), row.recoveries()) == (1, 1)


@pytest.mark.parametrize("threshold", SILENT)
def test_moderate_co2_and_voc_do_nothing(threshold: str):
    row = Row(threshold)
    row.home.set("light.bedroom_lights", "on", {"brightness": 90})
    row.read(row.bad)
    row.read(row.clear)
    assert row.home.calls == []


@pytest.mark.parametrize(
    ("threshold", "still_high", "all_clear"),
    [
        pytest.param(
            "binary_sensor.bedroom_voc_severe",
            "300",
            ["Bedroom VOC no longer severe (300)"],
            id="VOC has no moderate alert to follow it",
        ),
        pytest.param(
            "binary_sensor.bedroom_co2_severe",
            "1500",
            ["Bedroom CO2 no longer severe (1500)"],
            id="CO2 has none either",
        ),
        pytest.param(
            "binary_sensor.bedroom_pm2_5_severe", "60", [], id="PM2.5 has one"
        ),
        pytest.param("binary_sensor.bedroom_nox_severe", "100", [], id="NOx has one"),
    ],
)
def test_a_severe_alert_says_so_when_no_moderate_recovery_will(
    threshold: str, still_high: str, all_clear: list[str]
):
    row = Row(threshold)
    row.read(row.bad)
    row.read(still_high)
    assert [p["message"] for p in row.home.pushes(recovery=True)] == all_clear


def test_an_outage_of_a_clear_reading_pushes_nothing():
    row = Row("binary_sensor.bedroom_temp_high")
    row.read("unavailable", then=HOUR)
    row.restart("unavailable")
    row.read(row.clear)
    assert row.home.calls == []


def test_a_spike_past_both_tiers_during_a_restart_sends_only_the_severe_alert():
    row = Row("binary_sensor.bedroom_pm2_5_severe")
    row.restart(row.bad)
    assert [push["tag"] for push in row.home.pushes()] == [row.tag]


def test_the_alert_names_the_source_reading():
    row = Row("binary_sensor.bedroom_pm2_5_high")
    row.read(row.bad)
    (push,) = row.home.pushes()
    assert push["message"] == "Bedroom PM2.5 is 41"


def test_every_hold_outlasts_the_startup_before_triggers_arm():
    held = templates("binary_sensor")
    for threshold in ROWS:
        sensor = held[f"{threshold}_held"]
        assert seconds(sensor["delay_on"]) > STARTUP_SECONDS
        assert seconds(sensor["delay_off"]) > STARTUP_SECONDS


@pytest.mark.parametrize(
    ("brightness", "pulses"),
    [pytest.param(8, 0, id="nightlight"), pytest.param(90, 1, id="lit")],
)
def test_an_air_alert_flashes_only_a_room_lit_above_the_nightlight(brightness, pulses):
    row = Row("binary_sensor.bedroom_pm2_5_high")
    row.home.set("light.bedroom_lights", "on", {"brightness": brightness})
    row.read(row.bad)
    services = [service for service, _ in row.home.calls]
    assert services.count("script.bedroom_alert_pulse") == pulses
    assert row.alerts() == 1
