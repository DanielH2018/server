"""The weekly reboot's schedule, read from the checkout, and `decide`'s deferral inside its window.

`deploy_tools/promotion_window.py` derives the window from a `Schedule`; this module reads that
`Schedule` from the checkout and words `decide`'s deferral.

THE INPUTS are the reboot cron's own variables in `estate/vars.yml`, read
from the checkout the way `bundle_census.published_tags` reads the inventory, so moving the
reboot moves the window. `promote.yml`'s `schedule:` cron is a literal GitHub reads, so a test
derives it with `promotion_window.end_cron` and fails when the two differ.

Run: uv run python scripts/deploy_tools/promote.py decide   (the window is read inside)
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import yaml


from lib import yaml_fast
from lib.repo_paths import ESTATE_VARS, REPO

from deploy_tools.promote_lib.prune import ReadError
from deploy_tools.promotion_window import Schedule, window

# The file, relative to the checkout `--repo` names.
SOURCE = ESTATE_VARS.relative_to(REPO)
# Each integer the window derives from, with its inclusive range.
_INTEGERS = {
    "weekly_reboot_minute": (0, 59),
    "weekly_reboot_hour": (0, 23),
    # Cron day-of-week, 0 = Sunday.
    "weekly_reboot_weekday": (0, 6),
    "weekly_reboot_shutdown_delay_minutes": (0, 24 * 60),
    "weekly_reboot_mute_recovery_minutes": (0, 24 * 60),
}
TIMEZONE_KEY = "weekly_reboot_timezone"


def read_schedule(repo: Path) -> Schedule:
    """The schedule in the checkout at `repo`.

    Raises:
        ReadError: the file is unreadable, a key is missing, a value is not an integer in
            range, such as a Jinja string, or the timezone is not UTC. GitHub reads a
            `schedule:` cron in UTC and a fixed cron cannot follow daylight saving.
    """
    path = repo / SOURCE
    try:
        data = yaml_fast.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise ReadError(f"{path}: {err}") from err
    data = data if isinstance(data, dict) else {}
    values = []
    for key, (low, high) in _INTEGERS.items():
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ReadError(f"{key} in {path} must be an integer, not {value!r}")
        if not low <= value <= high:
            raise ReadError(f"{key} in {path} is {value}, outside {low}..{high}")
        values.append(value)
    if data.get(TIMEZONE_KEY) != "UTC":
        raise ReadError(
            f"{TIMEZONE_KEY} in {path} is {data.get(TIMEZONE_KEY)!r}; the window and "
            "promote.yml's cron read UTC only"
        )
    return Schedule(*values)


def deferral(
    schedule: Callable[[], Schedule],
    timeout_s: Callable[[], int],
    now: Callable[[], datetime],
) -> str:
    """Why `decide` defers T, or "" when it promotes.

    `timeout_s` is T's own derived verify timeout, from the function `verify` calls, so the
    two never disagree. The clock is read last, after every other read of the run.

    Raises:
        ReadError: the schedule is unreadable, or T's timeout cannot be derived.
    """
    found = schedule()
    try:
        seconds = timeout_s()
    except (ValueError, yaml.YAMLError) as err:
        raise ReadError(f"T's verify timeout: {err}") from err
    held = window(found, seconds, now())
    if held is None:
        return ""
    start, end = held
    return (
        f"inside the weekly reboot's no-promotion window, {start:%a %H:%M} to "
        f"{end:%H:%M} UTC for a {seconds // 60}-minute verify timeout; the scheduled "
        "run at its end promotes master's tip"
    )
