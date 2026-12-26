"""The bedroom color follows the sun with as few radio commands as it can."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fake_home import AL, LAMP, LEFT, RIGHT, FakeHome, automation
from jinja_harness import render_macro

TRACK = automation("lighting.yaml", "bedroom_color_track")
STEEPEST_STEP = 245  # K in 15 min, just after sunrise in December


def _bulbs(*kelvins):
    return [SimpleNamespace(attributes={"color_temp_kelvin": k}) for k in kelvins]


@pytest.mark.parametrize(
    ("target", "shown", "due"),
    [
        pytest.param(2749, (2700, 2700, 2700), False, id="not moved"),
        pytest.param(2750, (2700, 2700, 2700), True, id="warmer bulbs"),
        pytest.param(2650, (2700, 2700, 2700), True, id="cooler bulbs"),
        pytest.param(2700, (2700, 2700, 2600), True, id="one bulb missed the last one"),
        pytest.param(2700, (2700, None, 2710), False, id="a bulb without a color temp"),
        pytest.param(2700, (None, None, None), False, id="nothing to compare"),
        pytest.param(None, (2700, 2700, 2700), False, id="unreadable target"),
    ],
)
def test_color_step_due(target, shown, due):
    assert render_macro("lighting.jinja", "color_step_due", target, _bulbs(*shown)) == (
        str(due)
    )


def test_a_step_that_every_bulb_missed_is_sent_again():
    home = FakeHome(datetime(2026, 12, 21, 14, tzinfo=timezone.utc))
    home.light(brightness_pct=45, color_mode="color_temp", color_temp_kelvin=2200)
    home.states["input_number.bedroom_light_expected_color_temp"] = "2200"
    home.attributes[(AL, "color_temp_kelvin")] = 2200 + STEEPEST_STEP
    home.lost_replies = dict.fromkeys((RIGHT, LAMP, LEFT), 1)
    assert home.run_automation(TRACK), "the first command"
    assert home.run_automation(TRACK), "the command after the missed one"
    assert {look["color_temp_kelvin"] for _, look in home.bulbs.values()} == {2445}
    assert not home.run_automation(TRACK), "every bulb shows the color"
