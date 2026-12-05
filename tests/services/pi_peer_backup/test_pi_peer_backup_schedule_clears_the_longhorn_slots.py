"""The pi-peer-backup CronJob must not attach its PVC at the minute a Longhorn job runs.

Longhorn's recurring jobs fire in UTC; the CronJob follows `tz` (America/Chicago), so the UTC
minute it lands on moves with DST. A local time that clears the 03:30 UTC daily tick under CST
lands on 04:30 UTC under CDT, the weekly shard's slot. A pod attaching the PVC at a slot minute
makes the recurring job refuse the volume (`invalid state for recurring job: attaching`), and
the shard finishes green with the volume skipped.

The slots are read from the `longhorn-backup` role (the daily and weekly crons) and the k3s role
(the restore drill), not restated here, so moving a Longhorn cron re-runs this
guard against the new value. Both DST offsets are checked: a slot clear in September is not
clear in December unless both are.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES, LONGHORN_BACKUP_ROLE
from _helpers import load_yaml

PI_PEER_DEFAULTS = K8S_ROLES / "pi-peer-backup/defaults/main.yml"
BACKUP_DEFAULTS = LONGHORN_BACKUP_ROLE / "defaults" / "main.yml"
DRILL_DEFAULTS = K8S_ROLES / "longhorn-restore-drill" / "defaults" / "main.yml"

# One date under each offset America/Chicago uses.
CDT_DAY = datetime(2026, 9, 19, tzinfo=ZoneInfo("UTC"))
CST_DAY = datetime(2026, 12, 19, tzinfo=ZoneInfo("UTC"))


def _hhmm(cron: str) -> tuple[int, int]:
    minute, hour = cron.split()[:2]
    return int(hour), int(minute)


def _utc_minutes(local_cron: str, tz: str) -> set[tuple[int, int]]:
    """The (hour, minute) UTC slots a `tz`-scheduled cron lands on across the year."""
    hour, minute = _hhmm(local_cron)
    slots = set()
    for day in (CDT_DAY, CST_DAY):
        local = day.astimezone(ZoneInfo(tz)).replace(hour=hour, minute=minute)
        utc = local.astimezone(ZoneInfo("UTC"))
        slots.add((utc.hour, utc.minute))
    return slots


def _longhorn_slots() -> dict[str, tuple[int, int]]:
    """Every Longhorn job that attaches or snapshots a backed-up volume, by UTC slot."""
    drill: dict = as_object(load_yaml(DRILL_DEFAULTS), "defaults/main.yml")
    backup: dict = as_object(load_yaml(BACKUP_DEFAULTS), "defaults/main.yml")
    return {
        "daily backup": _hhmm(backup["k3s_longhorn_backup_cron"]),
        "restore drill": _hhmm(drill["k3s_longhorn_restore_drill_cron"]),
        "weekly shard": _hhmm(backup["k3s_longhorn_weekly_backup_minute_hour"]),
    }


def _collisions(local_cron: str) -> dict[str, tuple[int, int]]:
    tz = shared_vars()["tz"]
    landed = _utc_minutes(local_cron, tz)
    return {name: slot for name, slot in _longhorn_slots().items() if slot in landed}


def test_the_deployed_schedule_is_clear_under_both_offsets() -> None:
    """CLEAN half: the value in defaults lands on no Longhorn slot in either DST state."""
    defaults: dict = as_object(load_yaml(PI_PEER_DEFAULTS), "defaults/main.yml")
    schedule = defaults["pi_peer_backup_k8s_schedule"]
    assert _collisions(schedule) == {}, (
        f"pi_peer_backup_k8s_schedule {schedule!r} attaches the PVC while a Longhorn job "
        "runs; Longhorn refuses a volume in state `attaching` and skips it for the week"
    )


def test_the_slot_that_lost_a_weekly_backup_is_flagged() -> None:
    """FLAGGED half: 23:30 local collides under CDT and must still be caught."""
    assert _collisions("30 23 * * *") == {"weekly shard": (4, 30)}
