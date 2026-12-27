"""Run the role's shipped YAML against a simulated Home Assistant that can restart.

`run_steps` interprets an automation's or script's action list. `HomeSim` drives whole automations:
it holds entity states on a virtual clock, evaluates the shipped `threshold` and template sensors,
and fires the state triggers. It models the 2026.12.3 behaviour an outage or a restart depends on:

- A `threshold` sensor saves nothing. It is `unknown` without a reading, and its first reading after
  that counts from `off`, so a value inside the hysteresis band reads `off`.
- A template binary sensor restores a saved `on` or `off`, then renders when HA starts. A render that
  differs from the state waits out `delay_on` or `delay_off`, and a render that agrees cancels the wait.
- Triggers are armed after that first render, up to 15 s later. A restart cancels every timer.
"""

import ast
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

import pytest
import yaml
from jinja_harness import render_template

FILES = Path(__file__).resolve().parent.parent / "files"
STARTUP_SECONDS = 15


class _Loader(yaml.SafeLoader):
    """Reads each of Home Assistant's own tags, such as `!include`, as None."""


_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


@cache
def load_yaml(path: Path):
    return yaml.load(path.read_text(), Loader=_Loader)


class House(Protocol):
    """What `run_steps` needs from the thing it acts on."""

    def context(self) -> dict: ...
    def call(self, service: str, data: dict) -> None: ...
    def delay(self, seconds: int) -> None: ...


def seconds(clock: str) -> int:
    hours, minutes, secs = map(int, clock.split(":"))
    return hours * 3600 + minutes * 60 + secs


def as_timestamp(value, default=None):
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        return datetime.fromisoformat(value).timestamp()
    except TypeError, ValueError:
        return default


def _render(value, scope: dict):
    """Render like HA does, which turns a rendered Python literal into its native type."""
    if isinstance(value, dict):
        return {k: _render(v, scope) for k, v in value.items()}
    if not isinstance(value, str):
        return value
    text = render_template(value, **scope)
    try:
        return ast.literal_eval(text)
    except ValueError, SyntaxError:
        return text


def passes(condition, live: dict) -> bool:
    """Whether a condition, a template shorthand or a list of either is true."""
    if isinstance(condition, list):
        return all(passes(c, live) for c in condition)
    if isinstance(condition, str):
        return bool(_render(condition, live))
    kind = condition["condition"]
    if kind == "template":
        return bool(_render(condition["value_template"], live))
    if kind == "trigger":
        return live["trigger"].id == condition["id"]
    if kind == "state":
        return live["is_state"](condition["entity_id"], condition["state"])
    pytest.fail(f"condition type the runner does not know: {condition}")


def run_steps(steps: list, house: House, scope: dict) -> bool:
    """Run the steps in order; False means a condition step stopped the run."""
    for step in steps:
        live = {**scope, **house.context()}
        if "variables" in step:
            for name, value in step["variables"].items():
                scope[name] = _render(value, {**scope, **house.context()})
        elif "condition" in step:
            if not passes(step, live):
                return False
        elif "delay" in step:
            house.delay(seconds(step["delay"]))
        elif "wait_template" in step:
            for _ in range(seconds(step["timeout"])):
                if passes(step["wait_template"], {**scope, **house.context()}):
                    break
                house.delay(1)
        elif "repeat" in step and "for_each" in step["repeat"]:
            for item in _render(step["repeat"]["for_each"], live):
                scope["repeat"] = SimpleNamespace(item=item)
                run_steps(step["repeat"]["sequence"], house, scope)
            scope["repeat"] = live.get("repeat")
        elif "repeat" in step:
            loop = step["repeat"]
            for index in range(1, 100):
                scope["repeat"] = SimpleNamespace(index=index)
                if "while" in loop and not passes(
                    loop["while"], {**scope, **house.context()}
                ):
                    break
                run_steps(loop["sequence"], house, scope)
                if "until" in loop and passes(
                    loop["until"], {**scope, **house.context()}
                ):
                    break
            else:
                pytest.fail("the retry loop has no bound")
        elif "if" in step:
            branch = "then" if passes(step["if"], live) else "else"
            run_steps(step.get(branch, []), house, scope)
        elif "choose" in step:
            for option in step["choose"]:
                if passes(option["conditions"], live):
                    run_steps(option["sequence"], house, scope)
                    break
            else:
                run_steps(step.get("default", []), house, scope)
        elif "service" in step:
            data: dict = {**step.get("target", {}), **step.get("data", {})}
            house.call(step["service"], {k: _render(v, live) for k, v in data.items()})
        else:
            pytest.fail(f"step type the runner does not know: {step}")
    return True


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def thresholds() -> dict[str, dict]:
    """Each `threshold` sensor's config, by entity id."""
    rows = load_yaml(FILES / "thresholds.yaml")
    return {f"binary_sensor.{slug(row['name'])}": row for row in rows}


def templates(domain: str) -> dict[str, dict]:
    """Each state-based template sensor's config, by entity id."""
    blocks = load_yaml(FILES / "templates.yaml")
    return {
        f"{domain}.{slug(sensor['name'])}": sensor
        for block in blocks
        if "trigger" not in block
        for sensor in block.get(domain, [])
    }


class ThresholdSensor:
    """HA's `threshold` platform for one row of thresholds.yaml."""

    def __init__(self, config: dict):
        self.config = config
        self.is_on: bool | None = None

    def read(self, state: str) -> tuple[str, dict]:
        upper: Any = self.config.get("upper")
        lower: Any = self.config.get("lower")
        hysteresis = self.config["hysteresis"]
        value = None if state in ("unknown", "unavailable") else float(state)
        if value is None:
            self.is_on = None
        else:
            past = value - upper if "upper" in self.config else lower - value
            if past > hysteresis:
                self.is_on = True
            elif past < -hysteresis or self.is_on is None:
                self.is_on = False
        return {None: "unknown", True: "on", False: "off"}[self.is_on], {
            "entity_id": self.config["entity_id"],
            "friendly_name": self.config["name"],
            "sensor_value": value,
            "upper": upper,
            "lower": lower,
            "hysteresis": hysteresis,
        }


class _States:
    """HA's `states`: called with an entity id, or read as `states.<domain>.<name>`."""

    def __init__(self, by_entity: dict[str, SimpleNamespace]):
        self._by_entity = by_entity

    def __call__(self, entity: str) -> str:
        found = self._by_entity.get(entity)
        return found.state if found else "unknown"

    def __getattr__(self, domain: str) -> SimpleNamespace:
        prefix = f"{domain}."
        return SimpleNamespace(
            **{
                entity.removeprefix(prefix): state
                for entity, state in self._by_entity.items()
                if entity.startswith(prefix)
            }
        )


class HomeSim:
    """The named automations, scripts and template sensors, over the entity states a test sets."""

    def __init__(
        self,
        states: dict[str, str],
        automations: tuple[str, ...],
        sensors: tuple[str, ...],
        scripts: tuple[str, ...] = (),
    ):
        self.now = datetime(2026, 12, 22, 14, 0, tzinfo=UTC)
        self.calls: list[tuple[str, dict]] = []
        self._states: dict[str, SimpleNamespace] = {}
        self._timers: dict[Any, tuple[datetime, Callable[[], None]]] = {}
        self._started = self._armed = False
        self._automations = [
            automation
            for path in sorted((FILES / "automations").glob("*.yaml"))
            for automation in load_yaml(path)
            if automation["id"] in automations
        ]
        self._scripts = {
            f"script.{name}": script
            for path in sorted((FILES / "scripts").glob("*.yaml"))
            for name, script in load_yaml(path).items()
            if name in scripts
        }
        self._binary = {
            k: v for k, v in templates("binary_sensor").items() if k in sensors
        }
        self._numeric = {k: v for k, v in templates("sensor").items() if k in sensors}
        self._sources = dict(states)
        self.restart()

    def restart(self, while_down: dict[str, str] | None = None) -> None:
        """Stop, change the named states while HA is down, then start and arm the triggers."""
        saved = {
            entity: self._states[entity].state
            for entity in self._binary
            if entity in self._states and self._states[entity].state in ("on", "off")
        }
        self._sources |= while_down or {}
        self._started = self._armed = False
        self._timers.clear()
        self._states.clear()
        self._rendered: dict[str, Any] = {}
        self._thresholds = {
            entity: ThresholdSensor(config)
            for entity, config in thresholds().items()
            if config["entity_id"] in self._sources
        }
        for entity, state in self._sources.items():
            self._write(entity, state)
        for entity in self._thresholds:
            self._read_threshold(entity)
        for entity in self._binary:
            self._write(entity, saved.get(entity, "unknown"))
        self._started = True
        self._render_templates()
        self.advance(STARTUP_SECONDS)
        self._armed = True

    def set(
        self,
        entity: str,
        state: str,
        attributes: dict | None = None,
        user_id: str | None = None,
    ) -> None:
        self._sources[entity] = state
        old = self._states.get(entity)
        attributes = attributes or (old.attributes if old else {})
        self._write(entity, state, attributes, user_id)

    def advance(self, by: float) -> None:
        end = self.now + timedelta(seconds=by)
        while due := [k for k, (at, _) in self._timers.items() if at <= end]:
            key = min(due, key=lambda k: self._timers[k][0])
            self.now, fire = self._timers.pop(key)
            fire()
        self.now = end

    def delay(self, seconds: int) -> None:
        self.advance(seconds)

    def state(self, entity: str) -> str:
        return _States(self._states)(entity)

    def pushes(self, recovery: bool = False) -> list[dict]:
        return [
            data
            for service, data in self.calls
            if service == "script.bedroom_notify"
            and data.get("recovery", False) is recovery
        ]

    def context(self) -> dict:
        def state_attr(entity: str, name: str):
            found = self._states.get(entity)
            return found.attributes.get(name) if found else None

        return {
            "states": _States(self._states),
            "is_state": lambda entity, value: self.state(entity) == value,
            "has_value": lambda e: self.state(e) not in ("unknown", "unavailable"),
            "state_attr": state_attr,
            "is_state_attr": lambda e, name, value: state_attr(e, name) == value,
            "now": lambda: self.now,
            "as_timestamp": as_timestamp,
            "timedelta": timedelta,
        }

    def call(self, service: str, data: dict) -> None:
        self.calls.append((service, data))
        if service in self._scripts:
            run_steps(self._scripts[service]["sequence"], self, dict(data))
        elif service.endswith((".turn_on", ".turn_off")):
            self.set(data["entity_id"], service.rpartition("_")[2])
        elif service == "fan.set_percentage":
            self._write(data["entity_id"], "on", {"percentage": data["percentage"]})
        elif service in ("input_number.set_value", "input_text.set_value"):
            self.set(data["entity_id"], str(data["value"]))

    def _write(
        self,
        entity: str,
        state: str,
        attributes: dict | None = None,
        user_id: str | None = None,
    ) -> None:
        old = self._states.get(entity)
        attributes = attributes or {}
        if old and (old.state, old.attributes) == (state, attributes):
            return
        same = old is not None and old.state == state
        self._states[entity] = SimpleNamespace(
            entity_id=entity,
            state=state,
            attributes=attributes,
            last_changed=old.last_changed if old and same else self.now,
            context=SimpleNamespace(user_id=user_id, parent_id=None),
        )
        if not self._started:
            return
        for threshold, model in self._thresholds.items():
            if model.config["entity_id"] == entity:
                self._read_threshold(threshold)
        self._render_templates()
        if self._armed and not same:
            self._fire_triggers(entity, old, self._states[entity])

    def _read_threshold(self, entity: str) -> None:
        model = self._thresholds[entity]
        self._write(entity, *model.read(self.state(model.config["entity_id"])))

    def _render_templates(self) -> None:
        for entity, config in self._numeric.items():
            available = _render(config["availability"], self.context())
            value = _render(config["state"], self.context()) if available else None
            if self._rendered.get(entity, "never") != value:
                self._rendered[entity] = value
                self._write(entity, "unavailable" if value is None else str(value))
        for entity, config in self._binary.items():
            this = SimpleNamespace(entity_id=entity, state=self.state(entity))
            result = _render(config["state"], {**self.context(), "this": this})
            if self._rendered.get(entity) is not result:
                self._rendered[entity] = result
                self._follow_render(entity, "on" if result else "off", config)

    def _follow_render(self, entity: str, state: str, config: dict) -> None:
        self._timers.pop(entity, None)
        if state == self.state(entity):
            return
        wait = config.get(f"delay_{state}")
        if wait is None:
            self._write(entity, state)
            return
        due = self.now + timedelta(seconds=seconds(wait))
        self._timers[entity] = (due, lambda: self._write(entity, state))

    def _fire_triggers(self, entity: str, old, new) -> None:
        for automation in self._automations:
            for index, trigger in enumerate(automation["trigger"]):
                watched = trigger.get("entity_id")
                if trigger["platform"] != "state" or entity not in (
                    [watched] if isinstance(watched, str) else watched
                ):
                    continue
                key = (automation["id"], index, entity)
                self._timers.pop(key, None)
                if trigger.get("to", new.state) != new.state:
                    continue
                origins = trigger.get("from", old and old.state)
                if (old and old.state) not in (
                    origins if isinstance(origins, list) else [origins]
                ):
                    continue
                event = SimpleNamespace(
                    id=trigger.get("id"),
                    platform="state",
                    entity_id=entity,
                    from_state=old,
                    to_state=new,
                )

                def run(automation=automation, event=event) -> None:
                    scope = {"trigger": event}
                    live = {**scope, **self.context()}
                    if passes(automation.get("condition", []), live):
                        run_steps(automation["action"], self, scope)

                if "for" in trigger:
                    due = self.now + timedelta(seconds=seconds(trigger["for"]))
                    self._timers[key] = (due, run)
                else:
                    run()
