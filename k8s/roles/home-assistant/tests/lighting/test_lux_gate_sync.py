"""Cross-file guards for a number that ships in two places: the lux gate and the UPS shutdown delay.

The dusk lux threshold is duplicated as a literal in two places that MUST stay equal:
  - the `auto_light_allowed` macro (custom_templates/lighting.jinja) — `lux < N`, the gate used by
    binary_sensor.bedroom_auto_light_allowed; and
  - bedroom_presence_on's illuminance `numeric_state` trigger (files/automations/lighting.yaml) — `below: N`
    (a numeric_state trigger can't call a macro, so the value is inlined).

If they drift, the dusk trigger fires at one threshold while light_decision no-ops at another (a
dead-band where the room dims but the lights don't come on). This test fails on that drift — it
asserts the two literals match WITHOUT pinning the value, so a deliberate retune of both passes.
"""

import re

import yaml
from home_sim import FILES, HomeSim

# The threshold is scale-specific, so the gate template and the presence_on trigger must both read
# this sensor.
GATE_SENSOR = "sensor.aqara_t1_illuminance"


def _macro_lux_threshold() -> int:
    text = (FILES / "custom_templates" / "lighting.jinja").read_text()
    m = re.search(r"lux < (\d+)", text)
    assert m, "could not find `lux < N` in lighting.jinja (auto_light_allowed)"
    return int(m.group(1))


def _presence_on_trigger_threshold() -> int:
    autos = yaml.safe_load((FILES / "automations" / "lighting.yaml").read_text())
    presence_on = next(a for a in autos if a.get("id") == "bedroom_presence_on")
    illum = next(
        t
        for t in presence_on["trigger"]
        if t.get("entity_id") == GATE_SENSOR and "below" in t
    )
    return int(illum["below"])


def test_lux_gate_threshold_matches_across_files():
    assert _macro_lux_threshold() == _presence_on_trigger_threshold()


def test_gate_and_trigger_read_the_same_sensor():
    """The macro's threshold is calibrated to ONE sensor's scale.

    The FP300 and the T1 disagree by roughly 4x at the same instant (the bulbs swing the FP300 13x
    and the T1 1.6x), so a trigger reading a different sensor than the gate fires on a scale the
    threshold was never picked for. `_presence_on_trigger_threshold` already raises StopIteration if
    the trigger's entity drifts; this asserts the gate's own template reads the same one.
    """
    templates = (FILES / "templates.yaml").read_text()
    gate = templates[templates.index("bedroom_auto_light_allowed") :][:600]
    assert GATE_SENSOR in gate, (
        f"bedroom_auto_light_allowed no longer reads {GATE_SENSOR}"
    )


NUT_DEFAULTS = FILES.parents[1] / "nut" / "defaults" / "main.yml"
UPS_STATUS = "sensor.apc_ups_status_data"


def _power_cut_message() -> str:
    home = HomeSim(
        {
            UPS_STATUS: "OL",
            "sensor.apc_ups_battery_charge": "87",
            "sensor.apc_ups_battery_runtime": "1440",
        },
        automations=("ups_power_event",),
        sensors=(),
    )
    home.set(UPS_STATUS, "OB DISCHRG")
    (push,) = home.pushes()
    return push["message"]


def test_the_power_cut_message_gives_the_shutdown_delay():
    delay = yaml.safe_load(NUT_DEFAULTS.read_text())["nut_onbatt_shutdown_delay"]
    minutes = re.findall(r"(\d+) min", _power_cut_message())
    assert [int(m) * 60 for m in minutes] == [delay]
