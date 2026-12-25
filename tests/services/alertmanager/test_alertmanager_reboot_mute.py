"""Alertmanager's `weekly-reboot` mute covers the minutes the reboot schedule implies.

The mute derives from the reboot's `weekly_reboot_*` values and the lead and recovery allowance
in estate/vars.yml. This module holds the rendered mute to `tests/_reboot_mute.py`'s sum of
those values, at the committed schedule and at schedules whose window crosses midnight in
either direction. It also holds daniel-pi's `pi-kernel-upgrade` mute to the Pi's kernel-install
timer, and to the one route that carries it.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_reboot_mute.py
"""

import re

import pytest
from _reboot_mute import WEEKDAYS, kernel_window_minutes, mute_minutes, window_minutes
from renderer.renderer_lib import host as host_mode
from test_alertmanager_routing import reached, route_tree

DAYS = {day[:3].capitalize(): day for day in WEEKDAYS}


def test_the_mute_covers_the_window_at_the_committed_schedule():
    """Sunday 07:25 to 08:15, the window both plans name."""
    mute = mute_minutes()
    assert mute == window_minutes()
    assert (min(mute), max(mute) + 1) == (7 * 60 + 25, 8 * 60 + 15)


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
    # fact: k8s/roles/observability/CLAUDE.md#The weekly reboot mutes every paging route, never the Watchdog, and the Pi has an earlier mute
    mute = mute_minutes(**overrides)
    assert mute == window_minutes(**overrides)
    assert mute != mute_minutes()


def test_a_mute_that_reads_a_different_schedule_is_flagged():
    """The rejecting half: a mute moved without the reboot no longer covers the window."""
    assert mute_minutes(weekly_reboot_hour=3) != window_minutes()


@pytest.mark.parametrize(
    "overrides",
    [{}, {"pi_kernel_upgrade_lead_minutes": 30}, {"weekly_reboot_hour": 0}],
    ids=["committed", "shorter-lead", "lead-crosses"],
)
def test_the_kernel_mute_runs_from_the_pi_install_to_the_reboot_mute(overrides):
    """Sunday 06:00 to 07:25 at the committed schedule; the two mutes leave no gap."""
    kernel = mute_minutes("pi-kernel-upgrade", **overrides)
    assert kernel == kernel_window_minutes(**overrides)
    assert not kernel & mute_minutes(**overrides)
    if not overrides:
        assert (min(kernel), max(kernel) + 1) == (6 * 60, 7 * 60 + 25)


def test_the_pi_kernel_install_starts_when_its_mute_opens():
    """The timer and the mute read one variable, so the install never starts unmuted."""
    # fact: k8s/roles/observability/CLAUDE.md#The weekly reboot mutes every paging route, never the Watchdog, and the Pi has an earlier mute
    timer = (
        host_mode.render_host("daniel-pi")
        .files["/usr/lib/systemd/system/homelab-kernel-upgrade.timer"][0]
        .decode()
    )
    found = re.search(
        r"^OnCalendar=(\w{3}) \*-\*-\* (\d\d):(\d\d):00 UTC$", timer, re.M
    )
    assert found, timer
    day, hour, minute = found.groups()
    starts = WEEKDAYS.index(DAYS[day]) * 1440 + int(hour) * 60 + int(minute)
    kernel = kernel_window_minutes()
    assert starts == min(kernel)
    assert starts in mute_minutes("pi-kernel-upgrade")


def _routes(labels: dict[str, str]) -> list[list[str]]:
    return [r.get("mute_time_intervals", []) for r in reached(route_tree(), labels)]


def test_only_the_pi_s_alerts_take_the_kernel_mute():
    pi = {"alertname": "PiMemoryLow", "service": "daniel-pi", "severity": "warning"}
    box = {"alertname": "HostDiskFull", "service": "daniel-box", "severity": "critical"}
    assert all("pi-kernel-upgrade" in mutes for mutes in _routes(pi))
    assert not any("pi-kernel-upgrade" in mutes for mutes in _routes(box))
    assert all("weekly-reboot" in mutes for mutes in _routes(pi) + _routes(box))
