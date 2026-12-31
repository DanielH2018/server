"""An automation that messages the phone waits out one bad reading, or is named here.

The wait is a `delay_on` on the template sensor it watches. A `for:` on the trigger does not
count: a Home Assistant restart cancels it and nothing starts it again, so the message never goes.

Run: uv run pytest k8s/roles/home-assistant/tests/alerts/test_phone_alerts_take_a_second_reading.py
"""

from home_assistant.ha_state_model import (
    call_service,
    call_targets,
    iter_service_calls,
    load_role,
)
from home_sim import templates

# DECIDED: these message the phone without a held sensor (operator, 2026-12-26 for the first two).
SINGLE_READING = {
    "ups_power_event": "The servers shut down 8 minutes after a power cut.",
    "bedroom_window_close_advisor": "The next outdoor reading can be an hour away.",
    "ha_runtime_error_alert": "Reports an error that was already logged.",
    "bedroom_flush_held_notifications": "Delivers alerts that already waited.",
    "bedroom_arrive_home": "Clears a message.",
    "bedroom_fallback_wake": "Says that the wake routine ran.",
    "update_available_digest": "A weekly list.",
    "bedroom_away": "It switches the bedroom off 10 minutes after you leave. A restart in between "
    "loses it, which the role's docs name as a known gap.",
}
NOTIFIES = ("script.bedroom_notify", "notify.")


def _messages_the_phone(automation: dict) -> bool:
    return any(
        (call_service(call) or "").startswith(NOTIFIES)
        for call in iter_service_calls(automation["action"])
    )


def _waits(trigger: dict, held: set[str]) -> bool:
    watched = call_targets(trigger)
    return bool(watched) and set(watched) <= held


def _on_one_reading(automations: list[dict], held: set[str]) -> set[str]:
    return {
        automation["id"]
        for automation in automations
        if _messages_the_phone(automation)
        and not all(_waits(trigger, held) for trigger in automation["trigger"])
    }


def test_every_phone_alert_waits_or_is_a_named_exception():
    automations = load_role()["automation"]
    held = {
        entity
        for entity, sensor in templates("binary_sensor").items()
        if "delay_on" in sensor
    }
    messaging = {a["id"] for a in automations if _messages_the_phone(a)}

    assert {"bedroom_threshold_alert", "zigbee_bridge_offline"} <= messaging
    assert _on_one_reading(automations, held) == set(SINGLE_READING)


def test_an_alert_on_a_raw_sensor_is_flagged():
    message = [{"choose": [{"sequence": [{"service": "script.bedroom_notify"}]}]}]
    raw = {"platform": "state", "entity_id": "sensor.co2"}
    slow = {"platform": "state", "entity_id": ["binary_sensor.co2_held"]}
    automations = [
        {"id": "raw", "trigger": [slow, raw], "action": message},
        {"id": "timed", "trigger": [{**raw, "for": "00:01:00"}], "action": message},
        {"id": "held", "trigger": [slow], "action": message},
        {"id": "silent", "trigger": [raw], "action": [{"service": "light.turn_on"}]},
    ]

    assert _on_one_reading(automations, {"binary_sensor.co2_held"}) == {"raw", "timed"}
