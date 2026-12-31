"""Alertmanager's `weekly-reboot` mute covers the minutes the reboot schedule implies.

The mute derives from the reboot's `weekly_reboot_*` values and the lead and recovery allowance
in estate/vars.yml. This module holds the rendered mute to `tests/_reboot_mute.py`'s sum of
those values, at the committed schedule and at schedules whose window crosses midnight in
either direction. It also holds daniel-pi0's kernel-install timer to
`pi_kernel_upgrade_lead_minutes` before the reboot.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_reboot_mute.py
"""

import re

import pytest
from _reboot_mute import WEEKDAYS, kernel_install_minute, mute_minutes, window_minutes
from renderer.renderer_lib import host as host_mode

DAYS = {day[:3].capitalize(): day for day in WEEKDAYS}


@pytest.mark.parametrize(
    "overrides",
    [
        {"weekly_reboot_hour": 3, "weekly_reboot_minute": 10},
        {"weekly_reboot_shutdown_delay_minutes": 2},
        {"weekly_reboot_mute_recovery_minutes": 10},
        # The lead crosses midnight backwards, into Saturday.
        {"weekly_reboot_hour": 0, "weekly_reboot_minute": 2},
        # The recovery crosses midnight forwards, from Saturday into Sunday.
        {
            "weekly_reboot_weekday": 6,
            "weekly_reboot_hour": 23,
            "weekly_reboot_minute": 50,
        },
    ],
    ids=[
        "earlier",
        "shorter-delay",
        "shorter-recovery",
        "lead-crosses",
        "recovery-crosses",
    ],
)
def test_moving_the_reboot_moves_the_mute(overrides):
    # fact: k8s/roles/observability/CLAUDE.md#The weekly reboot mutes every page but the Watchdog and a rule that carries `mute: "false"`
    mute = mute_minutes(**overrides)
    assert mute == window_minutes(**overrides)
    assert mute != mute_minutes()


def test_a_mute_that_reads_a_different_schedule_is_flagged():
    """The rejecting half: a mute moved without the reboot no longer covers the window."""
    assert mute_minutes(weekly_reboot_hour=3) != window_minutes()


def test_the_pi_kernel_install_starts_its_lead_before_the_reboot():
    timer = (
        host_mode.render_host("daniel-pi0")
        .files["/usr/lib/systemd/system/homelab-kernel-upgrade.timer"][0]
        .decode()
    )
    found = re.search(
        r"^OnCalendar=(\w{3}) \*-\*-\* (\d\d):(\d\d):00 UTC$", timer, re.M
    )
    assert found, timer
    day, hour, minute = found.groups()
    starts = WEEKDAYS.index(DAYS[day]) * 1440 + int(hour) * 60 + int(minute)
    assert starts == kernel_install_minute()
