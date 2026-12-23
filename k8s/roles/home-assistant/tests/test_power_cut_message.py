"""The power-cut message names the minutes NUT waits before it powers the servers off.

system.yaml ships verbatim, so the message holds a copy of the NUT role's timer.
"""

import re

import yaml
from home_sim import FILES, HomeSim

NUT_DEFAULTS = FILES.parents[1] / "nut" / "defaults" / "main.yml"
STATUS = "sensor.apc_ups_status_data"


def _power_cut_message() -> str:
    home = HomeSim(
        {
            STATUS: "OL",
            "sensor.apc_ups_battery_charge": "87",
            "sensor.apc_ups_battery_runtime": "1440",
        },
        automations=("ups_power_event",),
        sensors=(),
    )
    home.set(STATUS, "OB DISCHRG")
    (push,) = home.pushes()
    return push["message"]


def test_the_power_cut_message_gives_the_shutdown_delay():
    delay = yaml.safe_load(NUT_DEFAULTS.read_text())["nut_onbatt_shutdown_delay"]
    minutes = re.findall(r"(\d+) min", _power_cut_message())
    assert [int(m) * 60 for m in minutes] == [delay]
