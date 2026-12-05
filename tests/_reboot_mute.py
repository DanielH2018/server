"""Alertmanager's `weekly-reboot` mute, as rendered and as the reboot schedule implies.

`mute_minutes` reads a mute Alertmanager is given. `window_minutes` is the sum the template
does, from the `weekly_reboot_*` values in estate/vars.yml alone, and `kernel_window_minutes`
the `pi-kernel-upgrade` mute's span, which `pi_kernel_upgrade_lead_minutes` opens. Both count minutes of the
week from Sunday 00:00, and both take the same template-variable overrides.
"""

from lib.estate import shared_vars
from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import render_role_template


GROUP_VARS = shared_vars()
MINUTES_PER_DAY = 24 * 60
MINUTES_PER_WEEK = 7 * MINUTES_PER_DAY
WEEKDAYS = [
    "sunday",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
]


def _clock(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def mute_minutes(name: str = "weekly-reboot", **overrides) -> set[int]:
    """The minutes of the week, from Sunday 00:00, that the rendered interval `name` mutes."""
    secret: dict = as_object(
        yaml_fast.safe_load(
            render_role_template(
                "observability", "alertmanager-secret.yaml.j2", overrides
            )
        ),
        "alertmanager-secret.yaml.j2",
    )
    config: dict = as_object(
        yaml_fast.safe_load(secret["stringData"]["alertmanager.yml"]),
        "alertmanager.yml",
    )
    [interval] = [i for i in config["time_intervals"] if i["name"] == name]
    minutes = set()
    for entry in interval["time_intervals"]:
        assert entry["location"] == GROUP_VARS["weekly_reboot_timezone"], entry
        for day in entry["weekdays"]:
            for span in entry["times"]:
                start = WEEKDAYS.index(day) * MINUTES_PER_DAY
                minutes |= set(
                    range(
                        start + _clock(span["start_time"]),
                        start + _clock(span["end_time"]),
                    )
                )
    return minutes


def _reboot_cron(values: dict) -> int:
    """The minute of the week the reboot's cron fires."""
    return (
        int(values["weekly_reboot_weekday"]) * MINUTES_PER_DAY
        + int(values["weekly_reboot_hour"]) * 60
        + int(values["weekly_reboot_minute"])
    )


def kernel_window_minutes(**overrides) -> set[int]:
    """The minutes from daniel-pi's kernel install to the opening of the reboot's mute."""
    values = {**GROUP_VARS, **overrides}
    cron = _reboot_cron(values)
    opens = cron - int(values["pi_kernel_upgrade_lead_minutes"])
    closes = cron - int(values["weekly_reboot_mute_lead_minutes"])
    return {minute % MINUTES_PER_WEEK for minute in range(opens, closes)}


def window_minutes(**overrides) -> set[int]:
    """The minutes of the week the schedule implies: lead before the cron, delay and recovery after."""
    values = {**GROUP_VARS, **overrides}
    lead = int(values["weekly_reboot_mute_lead_minutes"])
    opens = _reboot_cron(values) - lead
    duration = (
        lead
        + int(values["weekly_reboot_shutdown_delay_minutes"])
        + int(values["weekly_reboot_mute_recovery_minutes"])
    )
    return {(opens + offset) % MINUTES_PER_WEEK for offset in range(duration)}
