"""The light detector counts a write as manual only when a person made it.

An automation started by an MQTT, time or time_pattern trigger runs in a root context, so the Tap
Dial and the wake ramps write with parent_id none, exactly like a person does (#8384). The
discriminator is user_id, which Google Assistant, the dashboard and the companion app set. These
tests render the detector's real condition template against both kinds of context.

The fan detector cannot use user_id: the DREO cloud reports our own command back with no context. It
compares the level with the one the script armed first.
"""

from types import SimpleNamespace

from fake_home import automation
from home_sim import HomeSim, passes
from jinja_harness import render_template

LIGHT_DETECTOR = automation("lighting.yaml", "bedroom_manual_light_detect")

SYSTEM_WRITE = SimpleNamespace(id="ctx", parent_id=None, user_id=None)
PERSON_WRITE = SimpleNamespace(id="ctx", parent_id=None, user_id="a1b2c3")


def _passes(context: SimpleNamespace) -> bool:
    (gate,) = [
        c["value_template"]
        for c in LIGHT_DETECTOR["condition"]
        if "context" in str(c.get("value_template", ""))
    ]
    trigger = SimpleNamespace(
        from_state=SimpleNamespace(state="on"),
        to_state=SimpleNamespace(state="off", context=context),
    )
    return render_template(gate, trigger=trigger) == "True"


def test_a_root_context_system_write_is_not_manual():
    assert not _passes(SYSTEM_WRITE)


def test_a_dashboard_or_voice_write_is_manual():
    assert _passes(PERSON_WRITE)


FAN = "fan.tower_fan"
DETECTOR = automation("fan-and-air.yaml", "bedroom_fan_manual_detect")


class ReportingHome(HomeSim):
    """Asks the detector about the cloud's report the moment the fan is told to turn off."""

    manual: bool | None = None

    def call(self, service: str, data: dict) -> None:
        super().call(service, data)
        if service == "fan.turn_off":
            report = SimpleNamespace(
                from_state=SimpleNamespace(state="on"),
                to_state=SimpleNamespace(
                    state="off", context=SimpleNamespace(parent_id=None)
                ),
            )
            self.manual = passes(
                DETECTOR["condition"], {**self.context(), "trigger": report}
            )


def test_the_report_of_our_own_fan_off_is_not_manual():
    home = ReportingHome(
        {FAN: "on", "input_number.bedroom_fan_expected_level": "5"},
        automations=(),
        sensors=(),
        scripts=("bedroom_fan_set",),
    )
    home.call("script.bedroom_fan_set", {"reason": "off"})
    assert home.state(FAN) == "off"
    assert home.manual is False
