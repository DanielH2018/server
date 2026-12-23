"""Replaces Home Assistant's MQTT integration, so the simulated room is the broker."""

from collections.abc import Callable

import homeassistant.helpers.config_validation as cv
import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall, callback

DOMAIN = "mqtt"
CONFIG_SCHEMA = vol.Schema({}, extra=vol.ALLOW_EXTRA)
PUBLISH_SCHEMA = vol.Schema(
    {vol.Required("topic"): cv.string, vol.Required("payload"): cv.string},
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Register `mqtt.publish`, which hands the message to the room."""
    listeners: list[tuple[str, Callable[[str], None]]] = []
    hass.data[DOMAIN] = listeners

    @callback
    def publish(call: ServiceCall) -> None:
        hass.data["bedroom_sim"].on_publish(call.data["topic"], call.data["payload"])

    hass.services.async_register(DOMAIN, "publish", publish, schema=PUBLISH_SCHEMA)
    return True


@callback
def deliver(hass: HomeAssistant, topic: str, payload: str) -> None:
    """Send a message from the room to every trigger on `topic`."""
    for wanted, listener in list(hass.data[DOMAIN]):
        if wanted == topic:
            listener(payload)
