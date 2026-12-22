"""Lights that a script or a hand set keep their level through a Home Assistant restart.

Adaptive Lighting forgets which lights it was paused for when HA stops, and adapts every lit bulb as
it loads. `Home.restart` models that load, the unclean stop that loses helper states HA has not
saved, and bulbs that report over MQTT only after HA has started.
"""

from datetime import datetime, timezone

import pytest
import yaml
from fake_home import AL, LAMP, LEFT, OFF, RIGHT, FakeHome, automation
from home_sim import FILES

NOON = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
AL_LEVEL = 100
PERSIST = automation("lighting.yaml", "bedroom_al_pause_persist")


def _boots_with_only_once() -> bool:
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    config = yaml.load((FILES / "configuration.yaml").read_text(), Loader=_Loader)
    return config["adaptive_lighting"][0].get("only_once", False)


class Home(FakeHome):
    """A home with Adaptive Lighting's pause list and its two adaptation passes."""

    def __init__(self):
        super().__init__(NOON)
        self.only_once = False
        self.saved = dict(self.states)
        self.reports_at: dict[str, tuple[datetime, tuple]] = {}
        self.on_sleep = self._report
        self._set_paused([], was="on")

    @property
    def paused(self) -> list[str]:
        return self.attributes[(AL, "manual_control")]

    def _set_paused(self, bulbs: list[str], was: str) -> None:
        changed = self.attributes.get((AL, "manual_control")) != bulbs
        self.attributes[(AL, "manual_control")] = bulbs
        if changed:
            self.run_automation(
                PERSIST,
                id="pause_changed",
                from_state=_State(was),
                to_state=_State("on"),
            )

    def _report(self) -> None:
        for bulb, (when, look) in list(self.reports_at.items()):
            if self.now >= when:
                self.bulbs[bulb] = look
                del self.reports_at[bulb]

    def adapt(self) -> None:
        """AL's interval pass, and the forced one it runs as it loads or its settings change."""
        for bulb in self.lit():
            if bulb not in self.paused:
                self.bulbs[bulb] = ("on", {"brightness_pct": AL_LEVEL})

    def script_sets(self, level: int) -> None:
        self.light(brightness_pct=level)
        self._set_paused(list(self.bulbs), was="on")

    def al_takes_over(self) -> None:
        self._set_paused([], was="on")
        self.adapt()

    def call(self, service: str, data: dict) -> None:
        super().call(service, data)
        if service == "homeassistant.save_persistent_states":
            self.saved = dict(self.states)
        elif service == "adaptive_lighting.set_manual_control":
            lights = [b for b in self.bulbs if b in {*self.paused, *data["lights"]}]
            self.attributes[(AL, "manual_control")] = lights
        elif service == "adaptive_lighting.change_switch_settings":
            self.only_once = data["only_once"]
            self.adapt()

    def restart(self, report_after: float = 0) -> None:
        looks = dict(self.bulbs)
        self.states = dict(self.saved)
        self.only_once = _boots_with_only_once()
        if report_after:
            self.bulbs = {bulb: ("unavailable", {}) for bulb in looks}
            when = self.now.timestamp() + report_after
            self.reports_at = {
                bulb: (datetime.fromtimestamp(when, timezone.utc), look)
                for bulb, look in looks.items()
            }
        self.attributes[(AL, "manual_control")] = None
        self._set_paused([], was="unavailable")
        if not self.only_once:
            self.adapt()
        self.run_automation(PERSIST, id="start")
        self.adapt()


class _State:
    def __init__(self, state: str):
        self.state = state


@pytest.mark.parametrize("report_after", [0, 5])
def test_a_level_set_by_a_script_survives_two_restarts(report_after):
    home = Home()
    home.script_sets(45)
    home.restart(report_after)
    assert home.levels() == [45, 45, 45]
    home.restart(report_after)
    assert home.levels() == [45, 45, 45]


@pytest.mark.parametrize("report_after", [0, 5])
def test_lights_adaptive_lighting_owned_go_back_to_it(report_after):
    home = Home()
    home.script_sets(45)
    home.al_takes_over()
    home.light(brightness_pct=80)  # AL's target moved while HA was down
    home.restart(report_after)
    assert home.levels() == [AL_LEVEL] * 3
    assert home.only_once is False


def test_a_bulb_that_is_off_is_not_paused():
    home = Home()
    home.script_sets(45)
    home.bulbs[LEFT] = OFF
    home.restart()
    assert home.paused == [RIGHT, LAMP]


def test_a_bulb_that_never_reports_does_not_leave_adaptive_lighting_quiet():
    home = Home()
    home.script_sets(45)
    home.restart(report_after=3600)
    assert (home.now - NOON).total_seconds() == 60
    assert home.only_once is False
    assert home.paused == [RIGHT, LAMP, LEFT]


def test_the_flag_clears_with_lights_that_went_off_while_it_waited():
    home = Home()
    home.script_sets(45)
    home.bulbs = {bulb: OFF for bulb in home.bulbs}
    home.restart()
    assert home.states["input_boolean.bedroom_al_paused"] == "off"
