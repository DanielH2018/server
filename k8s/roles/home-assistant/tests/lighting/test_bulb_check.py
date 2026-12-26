"""bedroom_bulb_check asks the bulbs what they really show, and logs whether they agree."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fake_home import LAMP, LEFT, OFF, RIGHT, FakeHome, automation
from jinja_harness import render_macro

CHECK = automation("lighting.yaml", "bedroom_bulb_check")
WARM = {"brightness": 115, "color_mode": "color_temp", "color_temp_kelvin": 2700}


@pytest.mark.parametrize(
    ("lamp", "line"),
    [
        (("on", WARM), "in step"),
        (("unavailable", {}), "in step"),
        (OFF, "out of step: Right Light on 115 2700, Lamp off"),
        (
            ("on", {**WARM, "brightness": 60}),
            "out of step: Right Light on 115 2700, Lamp on 60 2700",
        ),
    ],
)
def test_the_log_line_names_each_bulb_when_they_differ(lamp, line):
    looks = {"Right Light": ("on", WARM), "Lamp": lamp}
    bulbs = [
        SimpleNamespace(
            entity_id=name, state=state, attributes={**look, "friendly_name": name}
        )
        for name, (state, look) in looks.items()
    ]
    assert render_macro("lighting.jinja", "bulb_check", bulbs) == line


def test_the_check_logs_what_the_bulbs_answer_not_what_was_shown():
    home = FakeHome(datetime(2026, 12, 21, 12, tzinfo=timezone.utc))
    home.light(**WARM)
    home.on_sleep = lambda: home.bulbs.update({LAMP: OFF})
    assert home.run_automation(CHECK)
    *asked, (service, line) = home.calls
    assert [data["topic"] for _, data in asked] == [
        f"zigbee2mqtt/{bulb.split('.')[1]}/get" for bulb in (RIGHT, LAMP, LEFT)
    ]
    assert service == "system_log.write"
    assert line["message"].startswith("Bulb check: out of step: ")
