"""Shows the simulated room to Home Assistant as real entities.

Each device comes back after a restart the way its real integration does: a Zigbee device reads
`unknown` until Zigbee2MQTT republishes it, a phone sensor restores its last saved state, and a
polled device has a value at once.
"""

import logging
from typing import Any, ClassVar

import probatio as vol
from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_TRANSITION,
    ATTR_XY_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.restore_state import RestoreEntity
from bedroom.room import BULBS, DISPLAY, FAN, PLUG, UNITS, WEATHER, ZIGBEE, Room, source

DOMAIN = "bedroom_sim"
_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = vol.Schema({}, extra=vol.ALLOW_EXTRA)
DOMAINS = (
    "light",
    "fan",
    "switch",
    "media_player",
    "sensor",
    "binary_sensor",
    "device_tracker",
    "weather",
)
REPUBLISH_AFTER = (
    32  # Zigbee2MQTT resends every cached state this long after a birth message
)
PHONE_SYNC = 15 * 60
FAN_LEVELS = 9


class Devices:
    """The room's link to one running Home Assistant."""

    def __init__(self, hass: HomeAssistant, room: Room):
        self.hass = hass
        self.room = room
        self.entities: dict[str, Any] = {}

    def on_publish(self, topic: str, payload: str) -> None:
        self.room.on_publish(topic, payload)

    def build(self, domain: str) -> list[Entity]:
        """Make the entities of one domain."""
        made: list[Any] = []
        if domain == "light":
            made = [BulbEntity(self, entity) for entity in BULBS]
        elif domain == "fan":
            made = [FanDevice(self, FAN)]
        elif domain == "switch":
            made = [Plug(self, PLUG)]
        elif domain == "media_player":
            made = [Display(self, DISPLAY)]
        else:
            for entity in self.room.readings:
                if entity.startswith(f"{domain}."):
                    kind = PhoneReading if source(entity) == "phone" else Reading
                    made.append(kind(self, entity))
        self.entities |= {entity.entity_id: entity for entity in made}
        return made

    def connect(self) -> None:
        """Start the reports that follow a Home Assistant start."""
        self.room.link = self
        self.room.after(REPUBLISH_AFTER, lambda: self._republish())
        self.room.after(PHONE_SYNC, lambda: self._sync_phone())

    def _republish(self) -> None:
        if self.room.link is not self:
            return
        for entity in self.entities.values():
            if source(entity.entity_id) in ZIGBEE:
                entity.heard = True
        self.show_everything()

    def _sync_phone(self) -> None:
        if self.room.link is not self:
            return
        for entity in self.entities.values():
            if source(entity.entity_id) == "phone":
                self.show(entity.entity_id)

    @callback
    def show(self, entity_id: str) -> None:
        if (entity := self.entities.get(entity_id)) and entity.hass:
            entity.heard = True
            entity.async_write_ha_state()

    @callback
    def show_everything(self) -> None:
        for entity in self.entities.values():
            if entity.hass and source(entity.entity_id) != "phone":
                entity.async_write_ha_state()

    @callback
    def show_bulb(self, entity_id: str, report: dict[str, Any]) -> None:
        bulb = self.entities[entity_id]
        bulb.report = report
        self.show(entity_id)

    def show_fan(self) -> None:
        self.show(FAN)

    def show_plug(self) -> None:
        self.show(PLUG)


class Device(Entity):
    """Common to every simulated device. `heard` is False until its first report after a start."""

    _attr_should_poll = False

    def __init__(self, devices: Devices, entity_id: str):
        self.devices = devices
        self.room = devices.room
        self.entity_id = entity_id
        self._attr_unique_id = entity_id
        self.heard = source(entity_id) not in ZIGBEE

    @property
    def available(self) -> bool:
        return self.room.available(self.entity_id)


class Reading(Device):
    """A sensor whose state is the room's reading."""

    @property
    def state(self) -> str | None:
        return self.room.reading(self.entity_id) if self.heard else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.entity_id == WEATHER:
            return self.room.weather
        unit = UNITS.get(self.entity_id)
        return {"unit_of_measurement": unit} if unit else {}


class PhoneReading(Reading, RestoreEntity):
    """A companion-app sensor: it restores its saved state and waits for the phone's next report."""

    async def async_added_to_hass(self) -> None:
        """Hold the saved state until a report arrives."""
        await super().async_added_to_hass()
        self.held = await self.async_get_last_state()
        self.heard = self.held is None

    @property
    def available(self) -> bool:
        return self.state != "unavailable"

    @property
    def state(self) -> str | None:
        held = getattr(self, "held", None)
        return (
            held.state
            if held and not self.heard
            else self.room.readings[self.entity_id]
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return (
            {"source_type": "gps"}
            if self.entity_id.startswith("device_tracker.")
            else {}
        )


class BulbEntity(Device, LightEntity):
    """A Hue bulb behind Zigbee2MQTT. Its state is the last report, never the command."""

    _attr_supported_color_modes: ClassVar[set[ColorMode]] = {
        ColorMode.COLOR_TEMP,
        ColorMode.XY,
    }
    _attr_supported_features = LightEntityFeature.TRANSITION
    _attr_min_color_temp_kelvin = 2237
    _attr_max_color_temp_kelvin = 6535

    def __init__(self, devices: Devices, entity_id: str):
        super().__init__(devices, entity_id)
        self.report = devices.room.last_shown(entity_id)

    @property
    def is_on(self) -> bool | None:
        return self.report["state"] == "on" if self.heard else None

    @property
    def brightness(self) -> int | None:
        return self.report.get("brightness")

    @property
    def color_mode(self) -> str | None:
        return self.report.get("color_mode")

    @property
    def color_temp_kelvin(self) -> int | None:
        return self.report.get("color_temp_kelvin")

    @property
    def xy_color(self) -> tuple[float, float] | None:
        return self.report.get("xy_color")

    async def async_turn_on(self, **kwargs: object) -> None:
        """Publish the command and return, as the MQTT light does."""
        command: dict[str, Any] = {"state": "ON"}
        for key in (
            ATTR_BRIGHTNESS,
            ATTR_COLOR_TEMP_KELVIN,
            ATTR_XY_COLOR,
            ATTR_TRANSITION,
        ):
            if key in kwargs:
                command[key] = kwargs[key]
        self.room.command_bulb(self.entity_id, command)

    async def async_turn_off(self, **_: object) -> None:
        """Publish the command and return, as the MQTT light does."""
        self.room.command_bulb(self.entity_id, {"state": "OFF"})


class FanDevice(Device, FanEntity):
    """The DREO tower fan: nine levels, and a requested percentage rounds up to one of them."""

    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.OSCILLATE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )
    _attr_speed_count = FAN_LEVELS

    def __init__(self, devices: Devices, entity_id: str):
        super().__init__(devices, entity_id)
        self.shown = dict(devices.room.fan)

    @property
    def is_on(self) -> bool:
        return self.room.fan["on"]

    @property
    def percentage(self) -> int:
        return int(self.room.fan["level"] * 100 / FAN_LEVELS)

    @property
    def oscillating(self) -> bool:
        return self.room.fan["oscillating"]

    async def async_turn_on(
        self,
        percentage: int | None = None,
        _preset_mode: str | None = None,
        **_: object,
    ) -> None:
        """Turn on at the given or the last level."""
        self.room.command_fan(on=True, level=self.room.fan["level"] or 1)
        if percentage is not None:
            await self.async_set_percentage(percentage)

    async def async_turn_off(self, **_: object) -> None:
        """Turn off, keeping the level."""
        self.room.command_fan(on=False)

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the level the percentage rounds up to."""
        level = -(-percentage * FAN_LEVELS // 100)
        self.room.command_fan(on=level > 0, level=level or self.room.fan["level"])

    async def async_oscillate(self, oscillating: bool) -> None:
        """Sweep or hold still."""
        self.room.command_fan(oscillating=oscillating)


class Plug(Device, SwitchEntity):
    """The air purifier's Zigbee plug."""

    @property
    def is_on(self) -> bool | None:
        return self.room.plug if self.heard else None

    async def async_turn_on(self, **_: object) -> None:
        """Power the purifier."""
        self.room.command_plug(True)

    async def async_turn_off(self, **_: object) -> None:
        """Cut the purifier's power."""
        self.room.command_plug(False)


class Display(Device, MediaPlayerEntity):
    """The Nest Hub, which either shows the dashboard or its ambient screen."""

    _attr_supported_features = MediaPlayerEntityFeature.TURN_OFF

    @property
    def state(self) -> str:
        return "playing" if self.room.dashboard else "off"

    @property
    def app_name(self) -> str | None:
        return "Home Assistant Lovelace" if self.room.dashboard else None

    async def async_turn_off(self) -> None:
        """Go back to the ambient screen."""
        self.room.dashboard = False
        self.async_write_ha_state()


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Add every device, and the services whose integrations need a network."""
    room: Room = config[DOMAIN]["room"]
    devices = hass.data[DOMAIN] = Devices(hass, room)
    for domain in DOMAINS:
        component = hass.data.get(domain)
        if not isinstance(component, EntityComponent):
            component = EntityComponent(_LOGGER, domain, hass)
        await component.async_add_entities(devices.build(domain))

    def push(device: str):
        @callback
        def send(call: ServiceCall) -> None:
            if room.has("offline:internet"):
                room.note("push-failed", device=device, **call.data)
                raise HomeAssistantError("the push service is unreachable")
            room.note("push", device=device, **call.data)

        return send

    hass.services.async_register("notify", "mobile_app_pixel_9_pro", push("phone"))
    hass.services.async_register("notify", "mobile_app_pixel_watch_3", push("watch"))

    @callback
    def show_dashboard(_: ServiceCall) -> None:
        room.dashboard = True
        devices.show(DISPLAY)

    hass.services.async_register("cast", "show_lovelace_view", show_dashboard)
    for domain, service in (
        ("google_assistant", "reload"),
        ("shell_command", "bedroom_display_quit_app"),
    ):
        hass.services.async_register(domain, service, lambda call: None)
    return True
