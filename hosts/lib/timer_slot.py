#!/usr/bin/python3 -B
"""Whether a weekly timer's slot is open, so a clock correction cannot start its job.

A host whose clock starts in the past after a power loss is corrected by NTP, and systemd then
starts every calendar timer whose slot lies in the gap. A job that must not run at any other time
asks this script first. The slot opens at the time the timer's own `OnCalendar=` names and stays
open for `LATE_MIN` minutes. It also needs a clock that NTP has synchronized since the last step,
because a wrong clock can read a time inside the slot.

usage: timer_slot.py [TIMER]

`ExecCondition=/usr/lib/homelab/timer_slot.py $TRIGGER_UNIT` guards a service whose hand start
must still work. systemd sets that variable to the timer on a timer's start and leaves it unset on
a hand start, and with no TIMER the script permits the run.

Exit codes: 0 to run the job, 3 when the slot is closed or the clock is not synchronized, and 255
when the timer or the clock cannot be read. `ExecCondition=` reads 3 as a skipped run, which leaves
the unit inactive, and 255 as a failed one.
"""

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
from typing import NamedTuple

from weekly_window import in_weekly_window

# A guarded reboot at the last minute has its host back before Alertmanager's `weekly-reboot` mute
# closes, and a guarded kernel install ends before the reboot.
LATE_MIN = 15
REFUSED = 3
UNREADABLE = 255

DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
# Every host runs Etc/UTC, so a schedule that names no zone is in UTC too.
_WEEKLY = re.compile(
    rf"OnCalendar=({'|'.join(DAYS)}) \*-\*-\* (\d\d):(\d\d):00(?: UTC)? ;"
)


class Slot(NamedTuple):
    """A weekly instant: the day in cron numbering, 0 for Sunday, and the UTC minute of it."""

    weekday: int
    minute_of_day: int


class Clock(NamedTuple):
    """One reading of the system clock, and whether NTP vouches for it."""

    now: dt.datetime
    synchronized: bool


def parse_slot(timers_calendar: str) -> Slot:
    """The slot in a timer's `TimersCalendar` property.

    Raises:
        ValueError: The timer does not have exactly one schedule of one weekday and time.
    """
    if timers_calendar.count("OnCalendar=") != 1:
        raise ValueError(f"not one schedule: {timers_calendar!r}")
    found = _WEEKLY.search(timers_calendar)
    if not found:
        raise ValueError(f"not a weekly schedule: {timers_calendar!r}")
    day, hour, minute = found.groups()
    return Slot(DAYS.index(day), int(hour) * 60 + int(minute))


def parse_clock(properties: str) -> Clock:
    """The clock in the `NTPSynchronized` and `TimeUSec` properties of timedatectl.

    Raises:
        ValueError: A property is missing, or the time is not in UTC.
    """
    values = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
    try:
        synchronized, stamp = values["NTPSynchronized"], values["TimeUSec"]
    except KeyError as missing:
        raise ValueError(f"timedatectl printed no {missing}") from None
    now = dt.datetime.strptime(stamp, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=dt.UTC)
    return Clock(now, synchronized == "yes")


def refusal(slot: Slot, clock: Clock) -> str | None:
    """Why a job of `slot` must not run at `clock`, or None when it may."""
    if not in_weekly_window(
        clock.now.timestamp(), *slot, before_min=0, after_min=LATE_MIN
    ):
        at = f"{slot.minute_of_day // 60:02d}:{slot.minute_of_day % 60:02d}"
        return (
            f"{clock.now:%a %Y-%m-%d %H:%M:%S} UTC is outside its slot, "
            f"{DAYS[slot.weekday]} {at} UTC and {LATE_MIN} minutes after"
        )
    if not clock.synchronized:
        return f"NTP has not synchronized the clock, which reads {clock.now:%Y-%m-%d %H:%M} UTC"
    return None


def _show(*argv: str) -> str:
    """The output of a systemd query, with its times in UTC."""
    return subprocess.run(
        argv,
        env={**os.environ, "TZ": "UTC"},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("timer", nargs="?", help="the timer whose slot must be open")
    timer = parser.parse_args().timer
    if timer is None:
        return 0
    try:
        slot = parse_slot(
            _show("systemctl", "show", "-p", "TimersCalendar", "--value", timer)
        )
        clock = parse_clock(
            _show("timedatectl", "show", "-p", "NTPSynchronized", "-p", "TimeUSec")
        )
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"cannot tell whether {timer} is in its slot: {error}")
        return UNREADABLE
    why = refusal(slot, clock)
    if why:
        print(f"not running the job of {timer}: {why}")
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
