"""The simulated bedroom's devices, and how the radio fails them."""

import logging
from dataclasses import dataclass, field

import pytest
from bedroom.log import tap_log
from bedroom.room import (
    BULB_ACK,
    BULB_GROUP,
    BULBS,
    PRESENCE,
    Room,
)

BULB = BULBS[0]


@dataclass
class House:
    """A room on a clock of its own, and what it told Home Assistant."""

    now: float = 1_802_100_000.0
    bulbs: dict[str, dict] = field(default_factory=dict)
    states: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        self.room = Room(self)
        self.room.link = self

    def show_bulb(self, entity: str, report: dict) -> None:
        self.bulbs[entity] = report

    def show(self, entity: str) -> None:
        self.states[entity] = self.room.reading(entity)

    def show_everything(self) -> None:
        pass

    def wait(self, seconds: float) -> None:
        end = self.now + seconds
        while (due := self.room.next_due()) <= end:
            self.now = max(self.now, due)
            self.room.advance()
        self.now = end


@pytest.fixture
def house() -> House:
    return House()


def test_a_bulb_that_misses_a_group_command_reads_as_if_it_obeyed_until_asked(
    house: House,
):
    house.room.command_group({"state": "ON", "brightness": 200})
    house.wait(1)
    house.room.fault(f"lost-command:{BULB}", 5)
    house.room.command_group({"state": "OFF"})
    house.wait(1)
    assert house.room.bulbs[BULB].on
    assert {report["state"] for report in house.bulbs.values()} == {"off"}
    house.room.on_publish(f"zigbee2mqtt/{BULB.removeprefix('light.')}/get", "{}")
    house.wait(1)
    assert house.bulbs[BULB]["state"] == house.bulbs[BULB_GROUP]["state"] == "on"


def test_a_lost_reply_leaves_home_assistant_with_the_old_state(house: House):
    house.room.command_bulb(BULB, {"state": "ON", "brightness": 200})
    house.wait(1)
    house.room.fault(f"lost-reply:{BULB}", 5)
    house.room.command_bulb(BULB, {"state": "OFF"})
    house.wait(1)
    assert not house.room.bulbs[BULB].on
    assert house.bulbs[BULB]["state"] == "on"


def test_a_bulb_back_from_an_outage_reports_its_real_state(house: House):
    house.room.command_bulb(BULB, {"state": "ON", "brightness": 200})
    house.wait(BULB_ACK + 0.1)
    house.room.fault(f"offline:{BULB}", 2)
    house.room.bulbs[BULB].on = False
    house.wait(130)
    assert house.bulbs[BULB] == {"state": "off"}


def test_a_still_sleeper_is_lost_until_they_stir(house: House):
    house.room.go("room")
    house.room.sleep(True)
    house.wait(30 * 60)
    assert house.states[PRESENCE] == "on"
    house.wait(60 * 60)
    assert house.states[PRESENCE] == "off"
    house.wait(32 * 60)
    assert house.states[PRESENCE] == "on"


def test_an_error_home_assistant_logs_reaches_the_journal(
    house: House, monkeypatch: pytest.MonkeyPatch
):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    tap_log(house.room)
    logger = logging.getLogger("homeassistant.components.automation.x")
    logger.error("division by %s", "zero")
    logger.warning("slow")
    entry = {"logger": logger.name, "message": "division by zero"}
    assert house.room.journal == [(house.now, "log", entry)]
