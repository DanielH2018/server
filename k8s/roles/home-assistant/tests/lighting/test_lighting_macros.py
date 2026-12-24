"""Unit tests for the bedroom lighting macros in custom_templates/lighting.jinja."""

import pytest
from jinja_harness import render_macro

LIGHT = "lighting.jinja"


def _window(elapsed):
    return render_macro(LIGHT, "in_wake_window", elapsed)


def _release_due(elapsed, released_min_ago, may_light=True, lights_off=False):
    """Whether a tick releases, `elapsed` min after the anchor and with a stamp that many min old."""
    return render_macro(
        LIGHT,
        "wake_release_due",
        elapsed,
        NOW - released_min_ago * MIN,
        NOW,
        may_light,
        lights_off,
    )


def _brightness(elapsed):
    return int(render_macro(LIGHT, "wake_brightness", elapsed))


def _allowed(in_window, illuminance, dark_fallback=False):
    return render_macro(
        LIGHT, "auto_light_allowed", in_window, illuminance, dark_fallback
    )


def test_in_wake_window_boundaries():
    assert _window(0) == "True"
    assert _window(15) == "True"  # the alarm is 1/3 in, not the end
    assert (
        _window(30) == "True"
    )  # alarm+15 is still mid-window (window is unchanged at [0,45))
    assert _window(44.99) == "True"
    assert _window(45) == "False"  # window ends 30 min AFTER the alarm
    assert _window(-1) == "False"  # unavailable-sensor sentinel


YESTERDAY = 24 * 60


def test_wake_release_due_is_a_bounded_catchup():
    # The release catch-up starts exactly where in_wake_window ends (45), with no gap or overlap,
    # and runs 45 more min.
    assert _release_due(44.99, YESTERDAY) == "False"  # still inside the ramp
    assert _release_due(45, YESTERDAY) == "True"  # window end: hand-off becomes due
    assert _release_due(89.99, YESTERDAY) == "True"  # catch-up covers a long boot
    assert _release_due(90, YESTERDAY) == "False"
    assert _release_due(-1, YESTERDAY) == "False"  # no morning alarm


def test_wake_release_due_only_once_per_anchor():
    assert _release_due(46, 1) == "False"  # this wake was released a minute ago
    assert _release_due(46, 47) == "True"  # the stamp belongs to an earlier wake
    no_stamp = render_macro(LIGHT, "wake_release_due", 46, None, NOW, True, False)
    assert no_stamp == "True"


def test_wake_release_due_waits_only_over_a_lit_room():
    assert _release_due(46, YESTERDAY, may_light=False, lights_off=False) == "False"
    assert _release_due(46, YESTERDAY, may_light=False, lights_off=True) == "True"


NOW = 1_800_000_000.0
MIN = 60


def _elapsed(ws_ts, lw_ts, now_ts=NOW):
    return float(render_macro(LIGHT, "wake_elapsed", ws_ts, lw_ts, now_ts))


def test_wake_elapsed_reads_whichever_anchor_started_today():
    assert _elapsed(NOW - 10 * MIN, NOW - 10 * MIN) == 10  # alarm morning: both stamped
    assert _elapsed(None, NOW - 20 * MIN) == 20  # fallback morning: no watch alarm
    assert _elapsed("unavailable", NOW - 20 * MIN) == 20
    assert _elapsed(NOW - 5 * MIN, None) == 5  # alarm with the person away: no stamp


def test_wake_elapsed_skips_an_anchor_dated_tomorrow():
    # wake_start is available but in the future while the fallback ramp runs off today's last_wake:
    # a wake_start-first read would see a negative elapsed.
    assert _elapsed(NOW + 23 * 60 * MIN, NOW - 15 * MIN) == 15


def test_wake_elapsed_prefers_the_latest_past_anchor():
    yesterday = NOW - 24 * 60 * MIN
    assert _elapsed(NOW - 10 * MIN, yesterday) == 10
    assert _elapsed(yesterday, NOW - 10 * MIN) == 10


def test_wake_elapsed_is_the_sentinel_without_a_past_anchor():
    assert _elapsed(None, None) == -1
    assert _elapsed(0, None) == -1  # an unset input_datetime reads 0
    assert _elapsed(NOW + 5 * MIN, None) == -1
    assert _window(_elapsed(None, None)) == "False"


def test_wake_brightness_curve_endpoints():
    assert _brightness(0) == 1  # 1% at window start (alarm-15)
    assert _brightness(15) == 3  # ~3% at the alarm (soft, non-jarring)
    assert (
        _brightness(35) == 20
    )  # still-dim knee at alarm+20 -> stays gentle past the alarm
    assert _brightness(45) == 100  # 100% at alarm+30 -> seamless AL hand-off, no pop


def test_wake_brightness_is_gentle_then_steep():
    # Each segment is steeper than the last: pre-alarm 2%/15min, alarm->knee 17%/20min, knee->full
    # 80%/10min.
    assert _brightness(7.5) == 2  # 1 + (3-1)*0.5 = 2
    assert _brightness(25) == 12  # 3 + (20-3)*(10/20) = 11.5 -> banker's round -> 12
    assert (
        _brightness(40) == 60
    )  # 20 + (100-20)*(5/10) -> the steep tail near window end


def test_auto_light_allowed_truth_table():
    assert _allowed(True, 1000) == "True"  # in-window wakes regardless of brightness
    assert _allowed(False, 40) == "True"  # dark enough
    assert _allowed(False, 89) == "True"
    assert _allowed(False, 90) == "False"  # strict < 90
    assert _allowed(False, 200) == "False"


def test_auto_light_allowed_threshold_clears_the_bulb_bleed_band():
    """The bulbs move the T1 between 49 (dark) and 79 (lit), so a threshold inside 49..79 would
    make the gate read its own output. Both ends of that band must land on the same verdict."""
    assert _allowed(False, 49) == _allowed(False, 79) == "True"


def test_auto_light_allowed_unknown_falls_back_to_the_sun():
    """The T1 reports only on change and parks at `unknown` after an HA restart or a Z2M rename.

    A non-numeric reading must defer to dark_fallback (the caller passes sun-below-horizon), NOT
    silently shut the gate — that would disable auto-lighting for a whole night.
    """
    assert _allowed(False, "unknown", True) == "True"  # night: still allowed
    assert _allowed(False, "unavailable", True) == "True"
    assert _allowed(False, "unknown", False) == "False"  # day: stays shut
    assert _allowed(True, "unknown", False) == "True"  # the wake window still wins


def _natural(hour, illuminance):
    return int(render_macro(LIGHT, "natural_brightness", hour, illuminance))


def test_natural_brightness_time_bands_dark_room():
    assert _natural(7, 0) == 55  # morning base, dark room -> factor 1.0
    assert _natural(12, 0) == 45  # daytime base
    assert _natural(20, 0) == 35  # evening base


def test_natural_brightness_dims_with_ambient():
    assert _natural(12, 75) == 9  # at this curve's own FP300 ceiling: 45 * 0.2
    assert _natural(12, 750) == 9  # above it: factor clamps at 0.2
    assert _natural(20, 0) > _natural(20, 70)  # brighter room -> dimmer output


def test_natural_brightness_deep_night_falls_back_low():
    assert _natural(3, 0) == 35  # 00:00-05:00 is the nightlight path; fallback base


def _decision(
    reason,
    manual_off=False,
    sleep_mode=False,
    person_home=True,
    presence=True,
    lux_allowed=True,
    light_on=False,
    wake_due=True,
):
    return render_macro(
        LIGHT,
        "light_decision",
        reason,
        manual_off,
        sleep_mode,
        person_home,
        presence,
        lux_allowed,
        light_on,
        wake_due,
    )


def test_light_decision_presence_all_gates_pass():
    assert _decision("presence") == "natural"


def test_light_decision_presence_each_gate_blocks():
    assert _decision("presence", manual_off=True) == "noop"
    assert _decision("presence", sleep_mode=True) == "noop"
    assert _decision("presence", person_home=False) == "noop"
    assert _decision("presence", presence=False) == "noop"
    assert _decision("presence", lux_allowed=False) == "noop"
    assert _decision("presence", light_on=True) == "noop"  # never re-stomp an on light


def test_light_decision_passthrough_reasons_are_ungated():
    # natural/off ignore the flags (the caller already gated); wake heeds only its own.
    assert _decision("natural", manual_off=True, person_home=False) == "natural"
    assert _decision("wake", lux_allowed=False) == "wake"
    assert _decision("wake", wake_due=False) == "noop"
    assert _decision("off", light_on=True) == "off"


def test_light_decision_unknown_reason_is_noop():
    assert _decision("bogus") == "noop"


def _exception(sleep_mode, hour, in_window):
    return render_macro(LIGHT, "natural_exception", sleep_mode, hour, in_window)


def test_natural_exception_selection():
    assert _exception(True, 23, False) == "nightlight"  # sleep mode, outside window
    assert _exception(False, 3, False) == "nightlight"  # deep night 00:00-05:00
    assert _exception(False, 12, False) == "default"  # daytime, no exception
    assert _exception(False, 7, True) == "wake"  # morning ramp window


def test_natural_exception_early_alarm_yields_to_wake():
    # An early alarm puts hour<5 inside the window: must be `wake`, not the 3% nightlight.
    assert _exception(False, 4, True) == "wake"
    assert _exception(True, 4, True) == "wake"  # even in sleep mode, the window wins
    assert _exception(False, 5, False) == "default"  # strict hour < 5 boundary


def _away_label(light_on, fan_on):
    return render_macro(LIGHT, "away_items_label", light_on, fan_on)


def test_away_items_label_truth_table():
    assert _away_label(True, True) == "lights + fan"
    assert _away_label(True, False) == "lights"
    assert _away_label(False, True) == "fan"
    assert _away_label(False, False) == ""  # nothing on -> gate stays silent


def _arrive(presence, manual_off, light_on):
    return render_macro(LIGHT, "arrive_relight_allowed", presence, manual_off, light_on)


def test_arrive_relight_allowed_truth_table():
    assert (
        _arrive(True, False, False) == "True"
    )  # present, not blocked, lights off -> relight
    assert _arrive(False, False, False) == "False"  # not in the room
    assert _arrive(True, True, False) == "False"  # manual-off engaged
    assert _arrive(True, False, True) == "False"  # already on -> never re-stomp


def test_wake_running_ends_with_the_window_or_a_stamp_of_this_wake():
    assert render_macro(LIGHT, "wake_running", 20, NOW - 21 * 60, NOW) == "True"
    assert render_macro(LIGHT, "wake_running", 20, NOW - 20 * 60, NOW) == "False"
    assert render_macro(LIGHT, "wake_running", 45, None, NOW) == "False"


def test_stamped_this_wake_counts_no_stamp_as_an_old_one():
    assert render_macro(LIGHT, "stamped_this_wake", 20, None, NOW) == "False"


@pytest.mark.parametrize(
    ("data", "level"),
    [
        ({"brightness_pct": 40}, 40),
        ({"brightness": 51}, 20),
        ({"brightness_step_pct": -40}, -10),
        ({"brightness_step": 51}, 50),
        ({"color_temp_kelvin": 2700}, None),
    ],
)
def test_asked_level_reads_every_way_to_name_a_level(data, level):
    asked = render_macro(LIGHT, "asked_level", data, 30)
    assert (float(asked) if asked else None) == (level and pytest.approx(level))


@pytest.mark.parametrize(
    ("elapsed", "empty_s", "lit_s", "due"),
    [
        (74.9, 3000, 3000, False),
        (75, 300, 3000, True),
        (75, 299, 3000, False),
        (76, 3000, 3000, False),
        (89.9, 300, 3000, True),
        (90, 300, 3000, False),
        (75, -1, 3000, False),
        (75, 3000, 240, True),
        (75, 3000, 239, False),
        (75, 3000, -1, False),
    ],
)
def test_wake_absence_due_waits_half_an_hour_after_the_window(
    elapsed, empty_s, lit_s, due
):
    assert render_macro(LIGHT, "wake_absence_due", elapsed, empty_s, lit_s) == str(due)


@pytest.mark.parametrize(
    ("brightness", "brighter"), [(None, False), (13, False), (14, True)]
)
def test_brighter_than_nightlight(brightness, brighter):
    assert render_macro(LIGHT, "brighter_than_nightlight", brightness) == str(brighter)


@pytest.mark.parametrize(
    ("wake_start", "old", "last_wake", "hour", "cancelled", "ends"),
    [
        # The 09:00 trigger. Anchors are minutes from now.
        (None, None, None, 9, False, True),
        (None, None, -46, 9, False, True),
        (None, None, -44, 9, False, False),
        (0, None, None, 9, False, False),
        (120, None, None, 9, False, False),
        (121, None, None, 9, False, True),
        (-0.01, None, None, 9, False, False),  # due at 09:00, and not stamped yet
        (-10, None, -50, 9, False, True),  # the second alarm rang inside the first ramp
        # The watch changed its alarm.
        (None, 30, None, 9, True, True),
        (None, 30, None, 8, True, False),
        (None, -15, -15, 10, True, False),
        (None, 10 * 60, None, 22, True, False),
        (None, None, None, 9, True, False),
        (24 * 60, 30, None, 10, True, True),
        (90, 30, None, 9, True, False),
    ],
)
def test_night_ends_without_a_wake(wake_start, old, last_wake, hour, cancelled, ends):
    ws, old_ws, lw = (
        None if minutes is None else NOW + minutes * 60
        for minutes in (wake_start, old, last_wake)
    )
    rendered = render_macro(
        LIGHT, "night_ends_without_a_wake", ws, old_ws, lw, NOW, hour, cancelled
    )
    assert rendered == str(ends)
