"""A real Home Assistant core, running the role's shipped files against a simulated room.

`Home` builds a config directory from the role's `files/`, boots Home Assistant on virtual time, and
can stop or kill it and boot it again on the same storage. Only the integrations that need a network
or a disk database are left out; `LEFT_OUT` names them.
"""

import asyncio
import logging
import random
import re
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from bedroom.clock import Clock, VirtualLoop
from bedroom.room import TRACKER, Room

if TYPE_CHECKING:
    from homeassistant.core import Event, State

STAND_INS = Path(__file__).resolve().parent.parent / "stand_ins"

LEFT_OUT = {
    "assist_pipeline": "voice; no automation reads it",
    "binary_sensor": None,
    "cloud": "needs Nabu Casa",
    "conversation": "voice; no automation reads it",
    "energy": "dashboards only",
    "file": "no automation reads it",
    "frontend": "needs the web server",
    "go2rtc": "cameras",
    "google_assistant": "needs Google; the reload service is a stand-in",
    "history": "needs the recorder",
    "homeassistant_alerts": "needs the internet",
    "logger": "the simulator reads the log itself",
    "logbook": "needs the recorder",
    "lovelace": "needs the web server",
    "media_source": "needs the web server",
    "mobile_app": "needs the web server; the room records both notify services",
    "my": "needs the web server",
    "prometheus": "needs the web server",
    "recorder": "needs a database",
    "rest": "needs the internet; the room supplies the outdoor readings",
    "sensor": "the UPS energy integral; no automation reads it",
    "shell_command": "the Hub's quit command is a stand-in",
    "stream": "cameras",
    "usage_prediction": "needs the recorder",
    "webhook": "needs the web server",
}
del LEFT_OUT["binary_sensor"]
# The live registry keeps the ids Adaptive Lighting gave its switches at first install, and the shipped
# files name those. A fresh registry would give other ids.
LIVE_IDS = {
    "switch.adaptive_lighting_bedroom": "switch.bedroom_adaptive_lighting_bedroom",
    "switch.adaptive_lighting_bedroom_sleep_mode": (
        "switch.adaptive_lighting_bedroom_adaptive_lighting_sleep_mode_bedroom"
    ),
}
MOCKED = ("http", "image_upload", "websocket_api")
ENTITY_ID = (
    r"\b(?:automation|binary_sensor|device_tracker|fan|input_\w+|light|media_player|person|script"
    r"|sensor|sun|switch|timer|weather)\.(?!jinja\b)[a-z0-9_]+\b"
)
ARM_AFTER = 12  # seconds from a start's first render until its triggers are armed


class LogTap(logging.Handler):
    """Copies Home Assistant's errors into the room's journal."""

    def __init__(self, room: Room):
        super().__init__(logging.ERROR)
        self.room = room

    def emit(self, record: logging.LogRecord) -> None:
        self.room.note("log", logger=record.name, message=record.getMessage())


class Home:
    """One house over time. `room` is the truth; `hass` is None while Home Assistant is down."""

    def __init__(
        self, files: Path, adaptive_lighting: Path, work: Path, clock: Clock, seed: int
    ):
        self.clock = clock
        self.room = Room(clock)
        self.hass: Any = None
        self.loop: VirtualLoop | None = None
        self.day_start = clock.now
        self._start_at: float | None = None
        self._nudge: asyncio.Future[None] | None = None
        self.room.on_new_plan = self._wake
        self._random = random.Random(seed)
        self._config = work / "config"
        self._build_config(files, adaptive_lighting)
        self._tap = LogTap(self.room)
        logging.getLogger().addHandler(self._tap)

    def _build_config(self, files: Path, adaptive_lighting: Path) -> None:
        shutil.copytree(files, self._config)
        parts = self._config / "custom_components"
        shutil.copytree(STAND_INS, parts, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(adaptive_lighting, parts / "adaptive_lighting")
        sys.path.insert(0, str(self._config))
        names = ("external_url", "internal_url", "google_assistant_project_id")
        lines = [f"{name}: https://home.example" for name in names]
        (self._config / "secrets.yaml").write_text("\n".join(lines) + "\n")
        (self._config / "google_service_account.json").write_text("{}")

    def move_out(self) -> None:
        """Undo what this house did to the process, so another can follow."""
        logging.getLogger().removeHandler(self._tap)
        sys.path.remove(str(self._config))
        for name in [n for n in sys.modules if n.split(".")[0] == "custom_components"]:
            del sys.modules[name]

    # Time

    def run_until(self, moment: float) -> None:
        """Play the room and Home Assistant up to `moment`, through any start that falls due."""
        while self._start_at is not None and self._start_at <= moment:
            self._play(self._start_at)
            self._start_at = None
            self.start()
        self._play(moment)

    def _play(self, moment: float) -> None:
        if self.loop:
            self.loop.run_until_complete(self._live(moment))
        while self.clock.now < moment:
            self.clock.jump(min(self.room.next_due(), moment))
            self.room.advance()

    async def _live(self, moment: float) -> None:
        assert self.loop
        while self.clock.now < moment:
            self._nudge = self.loop.create_future()
            timer = self.loop.call_at(min(self.room.next_due(), moment), self._wake)
            await self._nudge
            timer.cancel()
            self.room.advance()
        # Let the calls that this moment started finish.
        for _ in range(5):
            await asyncio.sleep(0)

    def _wake(self) -> None:
        """Let the room look again: its next moment arrived, or something new is due sooner."""
        if self._nudge and not self._nudge.done():
            self._nudge.set_result(None)

    # Starting and stopping

    def move_in(self) -> None:
        """Start Home Assistant for the first time, give its entities their live ids, and restart."""
        from homeassistant.helpers import entity_registry

        self.start()
        registry = entity_registry.async_get(self.hass)
        for made, live in LIVE_IDS.items():
            registry.async_update_entity(made, new_entity_id=live)
        self.run_until(self.clock.now + 60)
        self.stop(clean=True)
        self.start()
        self.run_until(self.clock.now + 60)
        missing = self.missing_entities()
        if missing:
            raise RuntimeError(
                f"the files name entities the simulated house lacks: {missing}"
            )

    def missing_entities(self) -> list[str]:
        """Entity ids the shipped files name and this Home Assistant does not have."""
        known = {state.entity_id for state in self.hass.states.async_all()}
        text = "\n".join(
            p.read_text() for p in sorted(self._config.glob("**/automations/*.yaml"))
        )
        for name in (
            "scripts/*.yaml",
            "templates.yaml",
            "scenes.yaml",
            "thresholds.yaml",
        ):
            text += "\n".join(p.read_text() for p in sorted(self._config.glob(name)))
        code = re.sub(r"(?m)(^|\s)#.*$", "", text)
        named = set(re.findall(ENTITY_ID, code)) - known
        return sorted(
            name
            for name in named
            if not self.hass.services.has_service(*name.split("."))
        )

    def start(self) -> None:
        """Boot Home Assistant, then arm its triggers `ARM_AFTER` seconds later."""
        random.seed(self._random.random())
        self.loop = VirtualLoop(self.clock)
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._boot())
        self.run_until(self.clock.now + ARM_AFTER)
        self.loop.run_until_complete(self._finish_start())
        self.room.note("ha", state="started")

    async def _boot(self) -> None:
        from homeassistant import bootstrap, loader
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.core import HomeAssistant

        bootstrap.DEFAULT_INTEGRATIONS = set()
        self.room.note("ha", state="starting")
        hass = self.hass = HomeAssistant(str(self._config))
        hass.config.skip_pip = True
        hass.config.latitude, hass.config.longitude = 40.0, -90.0
        loader.async_setup(hass)
        config = dict(await async_hass_config_yaml(hass))
        for name in LEFT_OUT:
            config.pop(name, None)
        config["bedroom_sim"] = {"room": self.room}
        config["mqtt"] = {}
        config["person"] = [
            {"name": "Daniel", "id": "daniel", "device_trackers": [TRACKER]}
        ]
        for name in MOCKED:
            hass.config.components.add(name)
        hass.http = MagicMock()
        if await bootstrap.async_from_config_dict(config, hass) is None:
            raise RuntimeError(
                "Home Assistant did not start; see the journal's log entries"
            )
        users = await hass.auth.async_get_users()
        self.user = users[0] if users else await hass.auth.async_create_user("Resident")
        hass.data["bedroom_sim"].connect()
        for state in hass.states.async_all():
            self._note_value(state.entity_id, None, state, by_user=False)
        hass.bus.async_listen("state_changed", self._note_state)
        hass.bus.async_listen("call_service", self._note_call)

    async def _finish_start(self) -> None:
        await self.hass.async_start()

    def stop(self, clean: bool) -> None:
        """Take Home Assistant down. A kill loses every state since the last 15-minute save."""
        assert self.loop
        if clean:
            self.loop.run_until_complete(self.hass.async_stop(force=True))
        self.room.link = None
        self.room.note("ha", state="stopped" if clean else "killed")
        for task in asyncio.all_tasks(self.loop):
            # A kill leaves tasks unfinished, and asyncio would log each one.
            task._log_destroy_pending = False  # ty: ignore[missing-attribute]  # pyright: ignore[reportAttributeAccessIssue]
        self.loop.close()
        self.hass = self.loop = self._nudge = None

    def restart(self, clean: bool, minutes: float) -> None:
        """Take Home Assistant down for that long. Life in the room goes on."""
        if self.loop:
            self.stop(clean)
            self._start_at = self.clock.now + minutes * 60

    # The journal

    def _note_state(self, event: Event) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        by_user = event.context.user_id is not None
        self._note_value(event.data["entity_id"], old, new, by_user=by_user)

    def _note_value(
        self, entity: str, old: State | None, new: State | None, *, by_user: bool
    ) -> None:
        self.room.note(
            "state",
            entity=entity,
            old=old and old.state,
            new=new and new.state,
            attributes=dict(new.attributes) if new else {},
            by_user=by_user,
        )

    def _note_call(self, event: Event) -> None:
        data = event.data
        self.room.note(
            "call",
            service=f"{data['domain']}.{data['service']}",
            data=dict(data["service_data"]),
            by_user=event.context.user_id is not None,
        )

    # What a person does through Home Assistant

    def call_as_user(self, service: str, data: dict[str, Any]) -> None:
        """Call a service as the dashboard or a voice assistant does, with a user in its context."""
        if not self.loop:
            return
        from homeassistant.core import Context

        domain, _, name = service.partition(".")
        self.loop.run_until_complete(
            self.hass.services.async_call(
                domain,
                name,
                data,
                blocking=False,
                context=Context(user_id=self.user.id),
            )
        )

    def turn_dial(self, action: str) -> None:
        """Send one Tap Dial action over MQTT."""
        self.room.note("dial", action=action)
        if not self.loop or self.room.has("zigbee"):
            return
        from custom_components.mqtt import deliver

        self.loop.call_soon(
            deliver, self.hass, "zigbee2mqtt/Tap Dial", f'{{"action": "{action}"}}'
        )
