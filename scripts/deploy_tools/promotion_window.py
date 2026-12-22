"""The weekly reboot's no-promotion window, and VERIFY_CAP_S, the verify cap that bounds it.

The reboot kills the soak Job's pod, recreates pods and fires critical rules after T0, and M2's
`weekly-reboot` mute is an Alertmanager route, so it silences nothing `verify` reads. A
promotion verifying across the reboot would therefore hold, and only the operator clears a
hold. So no promotion runs into it (docs/deploy/flux-deploy-plane.md, *No promotion runs into
the weekly reboot*).

THE WINDOW for a target T opens T's derived verify timeout before the reboot, so a promotion
that starts just before it still finishes verifying first, and closes when M2's mute ends:

    reboot = the cron's fire + weekly_reboot_shutdown_delay_minutes
    start  = reboot - T's timeout
    end    = reboot + weekly_reboot_mute_recovery_minutes      (exclusive)

The end is exclusive, so the scheduled run that fires at the end promotes rather than defers.
`weekly_reboot_mute_lead_minutes` opens the mute 10 minutes before the reboot, inside every
window, so it shortens none of them and the window does not read it.

`promote_lib/reboot_window.py` reads the `Schedule` from `estate/vars.yml` for `decide`,
`land-wait` and `land.sh`. A reader that holds no T, such as `land-wait` or monitor-bridge's
deploy-pipeline exporter, reports the widest window any T has, at VERIFY_CAP_S.

It imports nothing outside the standard library. monitor-bridge's pod ships it at
`/app/deploy_tools/promotion_window.py`
(`k8s/roles/monitor-bridge/defaults/main.yml:monitor_bridge_script_modules`), so the pod imports
it by the same dotted name a checkout does.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# The ceiling of every derived timeout, 5.5 hours. GitHub stops a hosted job at 6 hours, and a
# `verify` stopped by its job limit leaves no verdict, so `settle` writes `<T> unverified`,
# which names no Kustomization. Capping here makes `verify` print `failed` first, naming the
# names (docs/deploy/flux-deploy-plane.md, *The timeout follows the chain*). The three workflow limits are sized from this figure
# (the `promote-verify-timeout-holds-the-capped-derived-timeout` row of
# tests/repo/census_rows/test_census_rows_workflows.py).
# DECIDED: the clamp stands although the published bundle's all-changed chain is past it
# (#5868: 46014s with 135 Kustomizations, soak included, against 19800s). `verify`'s own wait is the same
# `promote_timeout`, so it stops at this cap too. Lifting only the soak's rendered wait would
# let the soak outlast a `verify` that has already written `failed=<names>`, and would pass no
# promotion. The soak's wait cannot shrink to the chain of what changed either: the render
# cannot know R's changed set (renderer_lib/soak.py). A narrow revision stays well under the
# cap. A revision that changes every tag at once, such as a renderer change, can fail at the
# cap, and the hold names the Kustomizations that had not settled. The remedy is a `verify`
# that re-enters rather than holding one runner (docs/archive/contracts.md, *Requests on C2*).
VERIFY_CAP_S = 330 * 60


@dataclass(frozen=True)
class Schedule:
    """The weekly reboot as estate/vars.yml states it.

    Attributes:
        minute, hour, weekday: the reboot cron's fields, `weekday` 0 for Sunday.
        delay_min: the minutes from the cron's fire to the reboot.
        recovery_min: the minutes M2's mute stays open after the reboot.
    """

    minute: int
    hour: int
    weekday: int
    delay_min: int
    recovery_min: int


def _fires(schedule: Schedule, now: datetime) -> list[datetime]:
    """The cron's fires in the week before `now`'s, in its week, and in the week after."""
    cron_day = (now.weekday() + 1) % 7  # datetime counts from Monday, cron from Sunday
    back = timedelta(days=(cron_day - schedule.weekday) % 7)
    fire = (now - back).replace(
        hour=schedule.hour, minute=schedule.minute, second=0, microsecond=0
    )
    return [fire + timedelta(weeks=k) for k in (-1, 0, 1)]


def window(
    schedule: Schedule, timeout_s: int, now: datetime
) -> tuple[datetime, datetime] | None:
    """The window `(start, end)` that holds `now`, for a target whose timeout is `timeout_s`.

    `now` is read in UTC, as the schedule is. None when `now` is outside every window.
    """
    now = now.astimezone(UTC)
    for fire in _fires(schedule, now):
        reboot = fire + timedelta(minutes=schedule.delay_min)
        start = reboot - timedelta(seconds=timeout_s)
        end = reboot + timedelta(minutes=schedule.recovery_min)
        if start <= now < end:
            return start, end
    return None


def end_cron(schedule: Schedule) -> str:
    """The `schedule:` cron, in UTC, that fires when the window ends."""
    fire = _fires(schedule, datetime(2026, 1, 4, tzinfo=UTC))[1]
    end = fire + timedelta(minutes=schedule.delay_min + schedule.recovery_min)
    return f"{end.minute} {end.hour} * * {(end.weekday() + 1) % 7}"


def remaining(
    schedule: Schedule, timeout_s: int, now: datetime
) -> tuple[int, datetime] | None:
    """`(seconds until the window ends, its end)` when `now` is inside one, else None.

    `land-wait` reads it with VERIFY_CAP_S, the widest window any T has, because it holds no
    T's bundle, and a T later than its merge may promote it.
    """
    held = window(schedule, timeout_s, now)
    return None if held is None else (int((held[1] - now).total_seconds()), held[1])
