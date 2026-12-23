"""The `platform: mqtt` trigger, on an exact topic."""

import json
from contextlib import suppress

import homeassistant.helpers.config_validation as cv
import probatio as vol
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback

TRIGGER_SCHEMA = cv.TRIGGER_BASE_SCHEMA.extend(
    {vol.Required("platform"): "mqtt", vol.Required("topic"): cv.string}
)


async def async_attach_trigger(
    hass: HomeAssistant, config: dict, action, trigger_info
) -> CALLBACK_TYPE:
    """Run the action with the fields Home Assistant's own MQTT trigger supplies."""
    job = HassJob(action)
    topic = config["topic"]

    @callback
    def received(payload: str) -> None:
        data = {
            **trigger_info["trigger_data"],
            "platform": "mqtt",
            "topic": topic,
            "payload": payload,
            "qos": 0,
            "description": f"mqtt topic {topic}",
        }
        with suppress(ValueError):
            data["payload_json"] = json.loads(payload)
        hass.async_run_hass_job(job, {"trigger": data})

    entry = (topic, received)
    hass.data["mqtt"].append(entry)
    return lambda: hass.data["mqtt"].remove(entry)
