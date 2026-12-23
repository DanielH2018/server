"""Plays a day through Home Assistant and returns its trace.

Runs in the environment that holds Home Assistant (`bedroom_sim.py` makes it), one house per process.
"""

import logging
import sys
import tempfile
import warnings
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

from bedroom.clock import Clock
from bedroom.day import BY_HAND, Day
from bedroom.home import Home
from bedroom.room import BEDTIME_MODE, CONTACT, WEATHER
from bedroom.trace import Trace

SETTLE = timedelta(minutes=5)  # for the first start, before the day begins


def play(day: Day, files: Path, adaptive_lighting: Path) -> Trace:
    """Play `day` with the Home Assistant files under `files`."""
    logging.basicConfig(level=logging.CRITICAL, force=True)
    # A killed Home Assistant drops its running coroutines, and each complains as it is collected.
    sys.unraisablehook = lambda _: None
    warnings.filterwarnings("ignore", "coroutine .* was never awaited", RuntimeWarning)
    begins = day.begins()
    with (
        tempfile.TemporaryDirectory(prefix="bedroom-sim-") as work,
        Clock(begins - SETTLE) as clock,
    ):
        home = Home(files, adaptive_lighting, Path(work), clock, day.seed)
        home.move_in()
        start = home.day_start = begins.timestamp()
        end = start + day.minutes * 60
        for event in day.events:
            moment = start + event.at * 60
            if moment >= end:
                break
            home.run_until(moment)
            if event.do in BY_HAND:
                home.room.note("act", name=event.do, args=event.args)
            ACTIONS[event.do](home, *event.args)
        home.run_until(end)
        if home.loop:
            home.stop(clean=False)
        home.move_out()
        return Trace(_plain(home.room.journal), start, end)


def _plain(value: object):
    """Copy Home Assistant's read-only dicts, enums and subclasses into plain JSON types."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_plain(item) for item in value]
    if value is None or type(value) in (bool, int, float, str):
        return value
    return str(value)


def _alarms(home: Home, *minutes: float) -> None:
    home.room.set_alarms([home.day_start + m * 60 for m in minutes])


def _dial(home: Home, action: str, times: int = 1) -> None:
    for _ in range(times):
        home.turn_dial(action)
        home.run_until(home.clock.now + 0.3)


def _voice(home: Home, level: str | int) -> None:
    lights: dict[str, Any] = {"entity_id": "light.bedroom_lights"}
    if level == "off":
        home.call_as_user("light.turn_off", lights)
    elif level == "on":
        home.call_as_user("light.turn_on", lights)
    else:
        home.call_as_user("light.turn_on", lights | {"brightness_pct": level})


def _fan_app(home: Home, percentage: int) -> None:
    fan = {"entity_id": "fan.tower_fan", "percentage": percentage}
    home.call_as_user("fan.set_percentage", fan)


def _tap(home: Home, action: str) -> None:
    if home.hass:
        home.hass.bus.async_fire("mobile_app_notification_action", {"action": action})


def _outdoors(home: Home, condition: str, temperature: float) -> None:
    home.room.weather = {"temperature": float(temperature)}
    home.room.read(WEATHER, condition)


ACTIONS: dict[str, Callable[..., None]] = {
    "go": lambda home, place: home.room.go(place),
    "sleep": lambda home: home.room.sleep(True),
    "wake": lambda home: home.room.sleep(False),
    "alarms": _alarms,
    "dial": _dial,
    "voice": _voice,
    "scene": lambda home, name: home.call_as_user(
        "scene.turn_on", {"entity_id": f"scene.{name}"}
    ),
    "fan_remote": lambda home, level: home.room.command_fan(
        on=level > 0, level=level or home.room.fan["level"]
    ),
    "fan_app": _fan_app,
    "tap": _tap,
    "window": lambda home, how: home.room.read(
        CONTACT, "on" if how == "open" else "off"
    ),
    "bedtime_mode": lambda home, mode: home.room.read(BEDTIME_MODE, mode),
    "dnd": lambda home, mode: home.room.read(
        "sensor.pixel_watch_3_do_not_disturb_sensor", mode
    ),
    "read": lambda home, entity, value: home.room.read(entity, value),
    "outdoors": _outdoors,
    "sky": lambda home, clearness: setattr(home.room, "clearness", clearness),
    "fault": lambda home, name, minutes: home.room.fault(name, minutes),
    "restart": lambda home, how, minutes: home.restart(how == "clean", minutes),
}
