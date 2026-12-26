"""The physical bedroom: what is true, whatever Home Assistant believes.

The room outlives every Home Assistant restart. It holds the bulbs, the fan, the plug, the person and
the readings, and it plays the faults: a command or a reply that Zigbee loses, a device that is
unreachable, a sensor that misreads. `stand_ins/bedroom_sim` shows it to Home Assistant.

Nothing here imports Home Assistant, so the rules and their tests can use it without one.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

BULBS = (
    "light.0x001788010ff4ac53",
    "light.0x001788010ff46108",
    "light.0x001788010ff47ed0",
)
BULB_GROUP = "light.bedroom_bulbs"  # Zigbee2MQTT's group of the three
FAN = "fan.tower_fan"
PLUG = "switch.air_purifier"
PRESENCE = "binary_sensor.aqara_fp300_presence"
ROOM_LUX = "sensor.aqara_fp300_illuminance"
WINDOW_LUX = "sensor.aqara_t1_illuminance"
CONTACT = "binary_sensor.window_sensor_contact"
BRIDGE = "binary_sensor.zigbee2mqtt_bridge_connection_state"
TRACKER = "device_tracker.pixel_9_pro"
NEXT_ALARM = "sensor.pixel_watch_3_next_alarm"
BEDTIME_MODE = "binary_sensor.pixel_watch_3_bedtime_mode"
WEATHER = "weather.forecast_home"
UPS = "sensor.apc_ups_status_data"
AIR = "sensor.bedroom_airgradient_one_"

# A made-up house in the shipped configuration's time zone.
LATITUDE, LONGITUDE = 40.0, -90.0

ABSENCE_DELAY = 60  # the FP300's `absence_delay_timer`
# The FP300 loses a motionless sleeper (docs/lighting-and-presence.md) and sees one who stirs.
SLEEPER_LOST_AFTER, SLEEPER_LOST_FOR, SLEEPER_STIRS_FOR = 40 * 60, 80 * 60, 4 * 60
ALARM_MOVES_AFTER = 5  # the watch moves `next_alarm` within seconds of ringing
FAN_ACK = 6  # DREO's cloud acknowledgement
BULB_ACK = 0.3
BULB_LUX, BULB_LUX_AT_WINDOW = 560, 30
TICK = 10
# A bulb's `brightness` follows the eye, so its light grows faster than the number. This curve gives the
# FP300 about 55 lx at 35%, which is what the real one reads at that level after dark.
LUX_CURVE = 2.2


@dataclass
class Bulb:
    """One bulb's real output, which fades on its own once a command has arrived."""

    entity: str
    on: bool = False
    level: float = 255.0
    colour: dict[str, Any] = field(
        default_factory=lambda: {"color_mode": "color_temp", "color_temp_kelvin": 2700}
    )
    fade: tuple[float, float, float] = (
        0.0,
        255.0,
        0.0,
    )  # start time, start level, seconds

    def level_at(self, now: float) -> float:
        """The output in 0-255; 0 while off."""
        if not self.on:
            return 0.0
        start, was, seconds = self.fade
        done = min(1.0, (now - start) / seconds) if seconds > 0 else 1.0
        return was + (self.level - was) * max(0.0, done)

    def obey(self, now: float, command: dict[str, Any]) -> None:
        """Apply a Zigbee2MQTT `set` payload that reached the bulb."""
        if command["state"] == "OFF":
            self.on = False
            return
        # A colour is a Zigbee command of its own, so one without a level leaves a running fade alone.
        if "brightness" in command or not self.on:
            was = self.level_at(now)
            self.level = max(1.0, float(command.get("brightness", self.level)))
            self.on = True
            self.fade = (now, was, float(command.get("transition", 0)))
        if "color_temp_kelvin" in command:
            self.colour = {
                "color_mode": "color_temp",
                "color_temp_kelvin": command["color_temp_kelvin"],
            }
        elif "xy_color" in command:
            self.colour = {"color_mode": "xy", "xy_color": tuple(command["xy_color"])}

    def report(self) -> dict[str, Any]:
        """What Zigbee2MQTT publishes: a command's end state, not the fade."""
        if not self.on:
            return {"state": "off"}
        return {"state": "on", "brightness": round(self.level), **self.colour}


def _start_readings() -> dict[str, str]:
    return {
        PRESENCE: "off",
        ROOM_LUX: "0",
        WINDOW_LUX: "0",
        CONTACT: "off",
        BRIDGE: "on",
        TRACKER: "home",
        NEXT_ALARM: "unavailable",
        BEDTIME_MODE: "off",
        WEATHER: "cloudy",
        UPS: "OL",
        "sensor.aqara_fp300_temperature": "70",
        "sensor.aqara_fp300_battery": "100",
        "sensor.aqara_t1_battery": "100",
        "sensor.window_sensor_battery": "100",
        "sensor.0x001788010f0ccda4_battery": "100",
        "sensor.pixel_watch_3_do_not_disturb_sensor": "off",
        "sensor.apc_ups_load": "20",
        "sensor.apc_ups_battery_charge": "100",
        "sensor.apc_ups_battery_runtime": "3000",
        "sensor.outdoor_pm2_5": "5",
        "sensor.outdoor_pm10": "10",
        AIR + "carbon_dioxide": "600",
        AIR + "pm2_5": "2",
        AIR + "voc_index": "100",
        AIR + "nox_index": "1",
        AIR + "temperature": "72",
        AIR + "humidity": "45",
    }


UNITS = {
    AIR + "carbon_dioxide": "ppm",
    AIR + "pm2_5": "µg/m³",
    AIR + "temperature": "°F",
    AIR + "humidity": "%",
    "sensor.aqara_fp300_temperature": "°F",
    "sensor.outdoor_pm2_5": "µg/m³",
    "sensor.outdoor_pm10": "µg/m³",
}


def source(entity: str) -> str:
    """Which outage takes `entity` down, and how its state comes back after a restart."""
    if entity in (BRIDGE,):
        return "bridge"
    if entity.startswith(AIR):
        return "airgradient"
    if "pixel" in entity:
        return "phone"
    if entity in (WEATHER,) or entity.startswith("sensor.outdoor"):
        return "internet"
    if entity.startswith("sensor.apc_ups"):
        return "ups"
    if entity == FAN:
        return "fan"
    if "fp300" in entity:
        return "fp300"
    if "window_sensor" in entity:
        return "contact"
    if "aqara_t1" in entity:
        return "t1"
    return entity


ZIGBEE = frozenset(
    {
        *("fp300", "contact", "t1", PLUG, *BULBS, BULB_GROUP),
        "sensor.0x001788010f0ccda4_battery",
    }
)


def sun_elevation(now: float) -> float:
    """The sun's height in degrees at the made-up house, good to about a degree."""
    moment = datetime.fromtimestamp(now, UTC)
    day = moment.timetuple().tm_yday
    declination = math.radians(-23.44 * math.cos(math.radians(360 / 365 * (day + 10))))
    hour_angle = math.radians(
        15 * (moment.hour + moment.minute / 60 + moment.second / 3600 - 12) + LONGITUDE
    )
    latitude = math.radians(LATITUDE)
    height = math.sin(latitude) * math.sin(declination) + math.cos(latitude) * math.cos(
        declination
    ) * math.cos(hour_angle)
    return math.degrees(math.asin(height))


class Timepiece(Protocol):
    """What tells the room the time: `clock.Clock`, or a stand-in for a test."""

    now: float


class Room:
    """The bedroom, its person and its radio.

    Attributes:
        place: Where the person is: `room`, `house` or `out`.
        asleep: Whether they are asleep, which only the rules may read.
        clearness: Daylight at the window, from 0 for closed blinds to 1 for a clear sky.
        faults: Each fault window as `name -> epoch seconds it ends`.
        journal: What happened, as `(time, kind, details)`.
    """

    def __init__(self, clock: Timepiece):
        self._clock = clock
        self.bulbs = {entity: Bulb(entity) for entity in BULBS}
        self._group = Bulb(BULB_GROUP)  # what Zigbee2MQTT assumes, not a real light
        self.readings = _start_readings()
        self.weather: dict[str, Any] = {"temperature": 60.0}
        self.fan: dict[str, Any] = {"on": False, "level": 0, "oscillating": False}
        self.plug = False
        self.place = "house"
        self.asleep = False
        self._slept_at = 0.0
        self.clearness = 0.5
        self.alarms: list[float] = []
        self.faults: dict[str, float] = {}
        self.journal: list[tuple[float, str, dict[str, Any]]] = []
        self.link: Any = (
            None  # the running Home Assistant's devices, or None while it is down
        )
        self.on_new_plan: Callable[[], None] = lambda: None
        self._pending: list[tuple[float, int, Callable[[], None]]] = []
        self._order = 0
        self._tick = (self.now // TICK + 1) * TICK
        self._left_at: float | None = None
        self._shown: dict[str, Any] = {}
        self._levels: list[float] = []

    # Time

    @property
    def now(self) -> float:
        """The time, in epoch seconds."""
        return self._clock.now

    def after(self, seconds: float, act: Callable[[], None]) -> None:
        """Run `act` that many seconds from now, whether or not Home Assistant is up."""
        self._order += 1
        self._pending.append((self.now + seconds, self._order, act))
        self.on_new_plan()

    def next_due(self) -> float:
        """When the room next has something to do."""
        return min([self._tick, *(at for at, _, _ in self._pending)])

    def advance(self) -> None:
        """Do what has fallen due. Call it no later than `next_due`."""
        due = sorted(p for p in self._pending if p[0] <= self.now)
        self._pending = [p for p in self._pending if p[0] > self.now]
        for _, _, act in due:
            act()
        if self.now >= self._tick:
            self._tick = (self.now // TICK + 1) * TICK
            self._measure()
            self._ring()

    def note(self, kind: str, **details: object) -> None:
        self.journal.append((self.now, kind, details))

    # Faults

    def reading(self, entity: str) -> str:
        """What the device reports. The bridge's last will says `off` when Zigbee is down."""
        return (
            "off" if entity == BRIDGE and self.has("zigbee") else self.readings[entity]
        )

    def fault(self, name: str, minutes: float) -> None:
        """Start a fault window. A device named after an outage reads `unavailable` until it ends."""
        until = self.now + minutes * 60
        self.note("fault", name=name, until=until)
        self.faults[name] = max(until, self.faults.get(name, 0))
        self._show_all()
        self.after(minutes * 60, self._show_all)
        if name.startswith("offline:") or name == "zigbee":
            # Zigbee2MQTT gives a returning bulb its cached state, then reads the real one.
            self.after(minutes * 60 + 3, self._read_back_bulbs)

    def has(self, name: str) -> bool:
        return self.faults.get(name, 0) > self.now

    def available(self, entity: str) -> bool:
        if entity == BULB_GROUP:
            return any(self.available(bulb) for bulb in BULBS)
        origin = source(entity)
        if origin in ZIGBEE and self.has("zigbee"):
            return False
        return not self.has(f"offline:{origin}")

    # Bulbs

    def level(self) -> float:
        """The bulbs' mean real output, in percent."""
        return (
            sum(b.level_at(self.now) for b in self.bulbs.values())
            / len(self.bulbs)
            / 2.55
        )

    def command_group(self, command: dict[str, Any]) -> None:
        """Send one `set` to the group. No bulb answers, and Zigbee2MQTT shows each as if it obeyed."""
        if self.has("zigbee"):
            return
        for entity in BULBS:
            self._transmit(entity, command)
        self._group.obey(self.now, command)
        report = self._group.report()
        for entity in BULBS:
            self.after(BULB_ACK, partial(self._show_bulb, entity, report))

    def command_bulb(self, entity: str, command: dict[str, Any]) -> None:
        """Send one `set` to one bulb, which answers unless the radio loses either message."""
        if self._transmit(entity, command) and not self.has(f"lost-reply:{entity}"):
            late = 8 if self.has(f"slow:{entity}") else BULB_ACK
            report = self.bulbs[entity].report()
            self.after(late, lambda: self._show_bulb(entity, report))

    def _transmit(self, entity: str, command: dict[str, Any]) -> bool:
        arrives = self.available(entity) and not self.has(f"lost-command:{entity}")
        if arrives:
            self.bulbs[entity].obey(self.now, command)
            self.after(
                min(1.0, float(command.get("transition", 0))) + 0.01, self._note_level
            )
        self.note("bulb", entity=entity, command=command, arrived=arrives)
        return arrives

    def _read_back_bulbs(self) -> None:
        for entity in BULBS:
            if self.available(entity) and not self.has(f"lost-reply:{entity}"):
                self._show_bulb(entity, self.bulbs[entity].report())

    def _show_bulb(self, entity: str, report: dict[str, Any]) -> None:
        """Show one bulb's report. Its group copies it, and reads off only once all three do."""
        self._shown[entity] = report
        if report["state"] == "on":
            self._group.obey(self.now, {**report, "state": "ON"})
        elif all(self.last_shown(bulb)["state"] == "off" for bulb in BULBS):
            self._group.on = False
        self._shown[BULB_GROUP] = self._group.report()
        for shown in (entity, BULB_GROUP):
            if self.link and self.available(shown):
                self.link.show_bulb(shown, self._shown[shown])

    # Fan and plug

    def command_fan(self, **change: object) -> None:
        """Send one command through DREO's cloud; the state comes back as a push."""
        if not self.available(FAN):
            return
        self.fan |= change
        self.note("fan", **self.fan)
        self.after(FAN_ACK, lambda: self.link and self.link.show_fan())

    def command_plug(self, on: bool) -> None:
        if self.available(PLUG):
            self.plug = on
            self.note("plug", on=on)
            self.after(BULB_ACK, lambda: self.link and self.link.show_plug())

    # Readings

    def read(self, entity: str, value: object) -> None:
        """Set a reading and report it, unless its device is out."""
        text = str(value)
        if self.readings.get(entity) == text:
            return
        self.readings[entity] = text
        self.note("reading", entity=entity, value=text)
        self._show(entity)

    def _show(self, entity: str) -> None:
        if self.link:
            self.link.show(entity)

    def _show_all(self) -> None:
        if self.link:
            self.link.show_everything()

    def _note_level(self) -> None:
        levels = [round(b.level_at(self.now) / 2.55, 1) for b in self.bulbs.values()]
        if levels != self._levels:
            self._levels = levels
            self.note("level", bulbs=levels, mean=round(sum(levels) / len(levels), 1))

    def _measure(self) -> None:
        self._note_level()
        daylight = (
            400
            * self.clearness
            * max(0.0, math.sin(math.radians(sun_elevation(self.now))))
        )
        output = (self.level() / 100) ** LUX_CURVE
        for entity, lux, step in (
            (ROOM_LUX, daylight * 0.35 + BULB_LUX * output, 0.15),
            (WINDOW_LUX, daylight + BULB_LUX_AT_WINDOW * output, 0.05),
        ):
            last = float(self.readings[entity])
            if abs(lux - last) > max(1.0, last * step):
                self.read(entity, round(lux))
        self._sense()

    def _sense(self) -> None:
        """Let the FP300 look: `on` at once, `off` a minute after it last saw someone."""
        sensed = self.place == "room" or self.has("presence-sticks")
        if self.has("presence-drops") or (self.asleep and self._lies_still()):
            sensed = False
        if sensed:
            self._left_at = None
            self.read(PRESENCE, "on")
        elif self._left_at is None:
            self._left_at = self.now
        elif self.now - self._left_at >= ABSENCE_DELAY:
            self.read(PRESENCE, "off")

    def _lies_still(self) -> bool:
        lost = self.now - self._slept_at - SLEEPER_LOST_AFTER
        cycle = SLEEPER_LOST_FOR + SLEEPER_STIRS_FOR
        return lost >= 0 and lost % cycle < SLEEPER_LOST_FOR

    # Person and watch

    def go(self, place: str) -> None:
        self.place = place
        self.note("person", place=place, asleep=self.asleep)
        # Off the ten-second tick, and apart from each other, so that a return never falls on the very
        # instant a timer that began at the departure runs out.
        self.after(1.7, self._sense)
        self.after(ABSENCE_DELAY + 2.2, self._sense)
        home = place != "out"
        # The phone reports a departure once it is clear of the house, and an arrival at the door.
        self.after(60 if home else 180, lambda: self._track(home))

    def _track(self, home: bool) -> None:
        if home == (self.place != "out"):
            self.read(TRACKER, "home" if home else "not_home")

    def sleep(self, asleep: bool) -> None:
        self.asleep = asleep
        self._slept_at = self.now
        self.note("person", place=self.place, asleep=asleep)

    def set_alarms(self, alarms: list[float]) -> None:
        self.alarms = sorted(alarms)
        self._next_alarm()

    def _next_alarm(self) -> None:
        if self.has("watch-frozen"):
            return
        ahead = [a for a in self.alarms if a > self.now]
        text = (
            datetime.fromtimestamp(ahead[0], UTC).isoformat()
            if ahead
            else "unavailable"
        )
        self.read(NEXT_ALARM, text)

    def _ring(self) -> None:
        for alarm in self.alarms:
            if self.now - TICK < alarm <= self.now:
                self.note("alarm", at=alarm)
                self.after(ALARM_MOVES_AFTER, self._next_alarm)

    # Messages from Home Assistant

    def on_publish(self, topic: str, payload: str) -> None:
        """Answer Zigbee2MQTT's `<ieee>/get`, unless the reply is lost."""
        name = topic.removeprefix("zigbee2mqtt/").removesuffix("/get")
        entity = f"light.{name}"
        self.note("publish", topic=topic, payload=json.loads(payload))
        if (
            topic.endswith("/get")
            and entity in self.bulbs
            and self.available(entity)
            and not self.has(f"lost-reply:{entity}")
        ):
            report = self.bulbs[entity].report()
            self.after(BULB_ACK, lambda: self._show_bulb(entity, report))

    def last_shown(self, entity: str) -> dict[str, Any]:
        """The bulb state Zigbee2MQTT holds, which is what a restarted Home Assistant is told."""
        return self._shown.get(entity, {"state": "off"})
