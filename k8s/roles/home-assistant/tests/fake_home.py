"""Run the role's real automations and scripts against a fake bedroom.

`FakeHome` is a room for `home_sim.run_steps`: three bulbs, a clock, the helpers, the light and wake
scripts, and the alert flash. It logs every other service call and does nothing. A test states the
room, fires a trigger or runs a script, and asserts the room after. `home_sim.HomeSim` is the one to
use when the test is about thresholds, template sensors or trigger timing.
"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import yaml
from home_sim import FILES, as_timestamp, passes, run_steps

GROUP = "light.bedroom_lights"
BULB_GROUP = "light.bedroom_bulbs"
AL = "switch.bedroom_adaptive_lighting_bedroom"
RIGHT = "light.0x001788010ff4ac53"
LAMP = "light.0x001788010ff46108"
LEFT = "light.0x001788010ff47ed0"
OFF = ("off", {})


def automation(filename: str, automation_id: str) -> dict:
    automations = yaml.safe_load((FILES / "automations" / filename).read_text())
    (found,) = [a for a in automations if a["id"] == automation_id]
    return found


def _percent(attributes: dict) -> float:
    if "brightness_pct" in attributes:
        return attributes["brightness_pct"]
    return attributes.get("brightness", 0) / 2.55


class _TurnedOff(Exception):
    """`script.turn_off` ended the script that was started with `script.turn_on`."""


class FakeHome:
    """The bedroom at `now`, with every light off, someone home, and no override set."""

    def __init__(self, now: datetime):
        self.now = now
        self.states = {
            "person.daniel": "home",
            "binary_sensor.aqara_fp300_presence": "on",
            "binary_sensor.bedroom_auto_light_allowed": "on",
            "binary_sensor.bedroom_in_wake_window": "off",
            "sensor.aqara_fp300_illuminance": "0",
            "sensor.bedroom_wake_start": "unavailable",
            "sun.sun": "above_horizon",
            "input_datetime.bedroom_last_wake": "unknown",
            "timer.bedroom_light_dial": "idle",
            "input_boolean.bedroom_fan_manual": "off",
            "input_boolean.bedroom_manual_off": "off",
            "input_boolean.bedroom_sleep_mode": "off",
            "input_text.bedroom_al_paused_bulbs": "unknown",
            "input_number.bedroom_light_expected_color_temp": "2700",
            "script.bedroom_lights_out": "off",
            AL: "on",
            "switch.adaptive_lighting_bedroom_adaptive_lighting_sleep_mode_bedroom": "off",
        }
        self.attributes: dict[tuple[str, str], Any] = {
            (AL, "color_temp_kelvin"): 2700,
            (AL, "manual_control_color"): [BULB_GROUP],
        }
        self.bulbs: dict[str, tuple[str, dict]] = {
            bulb: OFF for bulb in (RIGHT, LAMP, LEFT)
        }
        self.changed = {
            entity: now - timedelta(hours=1)
            for entity in (GROUP, "binary_sensor.aqara_fp300_presence")
        }
        self.calls: list[tuple[str, dict]] = []
        self.started: list[str] = []
        self.lost_replies: dict[str, int] = {}
        # How many commands each bulb is still to miss, and what a bulb that missed one really shows.
        self.missed: dict[str, int] = {}
        self.really: dict[str, tuple[str, dict]] = {}
        self.on_light_command: Callable[[SimpleNamespace], object] = lambda event: None
        self.on_sleep: Callable[[], None] = lambda: None
        self.scripts: dict[str, dict] = {}
        for name in ("lighting.yaml", "wake-and-sleep.yaml"):
            self.scripts.update(yaml.safe_load((FILES / "scripts" / name).read_text()))
        # Not bedroom_notify, which stays a logged call for the tests that read what was sent.
        alerts = yaml.safe_load((FILES / "scripts" / "alerts.yaml").read_text())
        self.scripts["bedroom_alert_pulse"] = alerts["bedroom_alert_pulse"]
        self.snapshots: dict[str, tuple[str, dict]] = {}

    def stamp(self, helper: str, when: datetime) -> None:
        self.states[helper] = when.strftime("%Y-%m-%d %H:%M:%S")
        self.attributes[(helper, "timestamp")] = when.timestamp()

    def light(self, **shown) -> None:
        self.bulbs = {bulb: ("on", dict(shown)) for bulb in self.bulbs}

    def levels(self) -> list[Any]:
        return [
            attributes.get("brightness_pct") for _, attributes in self.bulbs.values()
        ]

    def lit(self) -> list[str]:
        return [bulb for bulb, (state, _) in self.bulbs.items() if state == "on"]

    def delay(self, seconds: float) -> None:
        """Wait; a started script waits a second at a time, so that a test can act during it."""
        steps = int(seconds) if self.started else 1
        for _ in range(steps):
            self.now += timedelta(seconds=seconds / steps)
            self.on_sleep()
            if self.started and self.states[self.started[-1]] == "off":
                raise _TurnedOff

    def run_script(self, name: str, **fields) -> None:
        run_steps(self.scripts[name]["sequence"], self, dict(fields))

    def run_automation(self, config: dict, **trigger) -> bool:
        """Fire the automation; False means its conditions refused the trigger."""
        scope = {"trigger": SimpleNamespace(**trigger)}
        if not passes(config.get("condition", []), {**self.context(), **scope}):
            return False
        run_steps(config["action"], self, scope)
        return True

    def call(self, service: str, data: dict) -> None:
        self.calls.append((service, data))
        domain, _, name = service.partition(".")
        if domain == "script" and name in self.scripts:
            self.run_script(name, **data)
        elif service == "script.turn_on":
            self._start_script(data["entity_id"])
        elif service == "script.turn_off":
            self.states[data["entity_id"]] = "off"
        elif domain == "light":
            self.light_command(name, data)
        elif service == "mqtt.publish":
            bulb = f"light.{data['topic'].split('/')[1]}"
            self.bulbs[bulb] = self.really.pop(bulb, self.bulbs[bulb])
        elif domain in ("input_boolean", "switch"):
            ids = data["entity_id"]
            for entity_id in [ids] if isinstance(ids, str) else ids:
                self.states[entity_id] = name.removeprefix("turn_")
        elif service in ("input_number.set_value", "input_text.set_value"):
            self.states[data["entity_id"]] = str(data["value"])
        elif service == "input_datetime.set_datetime":
            when = datetime.fromisoformat(data["datetime"])
            ids = data["entity_id"]
            for helper in [ids] if isinstance(ids, str) else ids:
                self.stamp(helper, when.replace(tzinfo=timezone.utc))
        elif service == "scene.create":
            look = self.bulbs[self.lit()[0]] if self.lit() else OFF
            self.snapshots[f"scene.{data['scene_id']}"] = look
        elif service == "scene.turn_on":
            self._show_scene(data["entity_id"])

    def _start_script(self, entity_id: str) -> None:
        self.states[entity_id] = "on"
        self.started.append(entity_id)
        try:
            self.run_script(entity_id.partition(".")[2])
        except _TurnedOff:
            pass
        finally:
            self.started.pop()
            self.states[entity_id] = "off"

    def _show_scene(self, entity_id: str) -> None:
        if entity_id in self.snapshots:
            state, look = self.snapshots[entity_id]
            self.light_command(f"turn_{state}", {"entity_id": GROUP, **look})
            return
        scenes = yaml.safe_load((FILES / "scenes.yaml").read_text())
        (light,) = [
            scene["entities"][GROUP]
            for scene in scenes
            if f"scene.{scene['id']}" == entity_id
        ]
        shown = {k: v for k, v in light.items() if k != "state"}
        self.light_command("turn_on", {"entity_id": GROUP, **shown})

    def light_command(self, name: str, data: dict, user_id: str | None = None) -> None:
        """Send one light command; HA's group forwards its own to Zigbee2MQTT's group as a second call."""
        ids = data["entity_id"]
        ids = [ids] if isinstance(ids, str) else list(ids)
        self.on_light_command(
            SimpleNamespace(
                data=SimpleNamespace(
                    domain="light",
                    service=name,
                    service_data=SimpleNamespace(**{**data, "entity_id": ids}),
                ),
                context=SimpleNamespace(user_id=user_id),
            )
        )
        if GROUP in ids:
            self.light_command(name, {**data, "entity_id": BULB_GROUP}, user_id)
            return
        self.changed[GROUP] = self.now
        for bulb in self.bulbs if BULB_GROUP in ids else ids:
            if self.missed.get(bulb):
                self.missed[bulb] -= 1
                self.really.setdefault(bulb, self.bulbs[bulb])
            else:
                self.really.pop(bulb, None)
            shown = {k: v for k, v in data.items() if k != "entity_id"}
            if "brightness_step_pct" in shown:
                was = _percent(self.bulbs[bulb][1])
                shown["brightness_pct"] = was + shown.pop("brightness_step_pct")
            if self.lost_replies.get(bulb):
                self.lost_replies[bulb] -= 1
            elif name == "turn_off" or shown.get("brightness_pct", 1) < 0.5:
                self.bulbs[bulb] = OFF
            else:
                kept = dict(self.bulbs[bulb][1])
                if "brightness" in shown or "brightness_pct" in shown:
                    kept.pop("brightness", None)
                    kept.pop("brightness_pct", None)
                self.bulbs[bulb] = ("on", {**kept, **shown})

    def _state(self, entity_id: str) -> str:
        if entity_id in (GROUP, BULB_GROUP):
            if {state for state, _ in self.bulbs.values()} == {"unavailable"}:
                return "unavailable"
            return "on" if self.lit() else "off"
        if entity_id in self.bulbs:
            return self.bulbs[entity_id][0]
        return self.states[entity_id]

    def context(self) -> dict:
        home = self

        class States:
            def __call__(self, entity_id: str) -> str:
                return home._state(entity_id)

            def __getitem__(self, entity_id: str) -> SimpleNamespace:
                at = home.changed[entity_id]
                return SimpleNamespace(last_changed=at, last_updated=at)

        states = States()

        def state_attr(entity_id: str, name: str):
            # An MQTT group lists its members under another name than HA's own group does.
            if entity_id == BULB_GROUP and name == "group_entities":
                return list(self.bulbs)
            if entity_id == GROUP and name == "entity_id":
                # HA drops the members from its own group while that is unavailable.
                return None if states(GROUP) == "unavailable" else [BULB_GROUP]
            if entity_id == GROUP and name == "brightness" and self.lit():
                shown = [_percent(self.bulbs[bulb][1]) for bulb in self.lit()]
                return round(sum(shown) / len(shown) * 2.55)
            if entity_id == GROUP:
                return self.bulbs[self.lit()[0]][1].get(name) if self.lit() else None
            return self.attributes.get((entity_id, name))

        return {
            "states": states,
            "state_attr": state_attr,
            "is_state": lambda entity_id, state: states(entity_id) == state,
            "expand": lambda ids: [
                SimpleNamespace(
                    entity_id=i,
                    state=states(i),
                    attributes=self.bulbs[i][1] if i in self.bulbs else {},
                )
                for i in ids or []
            ],
            "now": lambda: self.now,
            "as_datetime": datetime.fromisoformat,
            "as_timestamp": as_timestamp,
            "timedelta": timedelta,
        }
