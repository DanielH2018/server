"""Pure decision core for the Longhorn backup-plane heartbeat (longhorn_backup_health.py).

The checks keep their numbers: 1 is the backup targets, 3 a backup that ended in Error, 4 the
coverage of every tiered volume, 7 the restore drill's age, and 8 its rotation. Check 12, k3s's
S3 etcd snapshots, lives in longhorn_etcd_s3_logic.py. Check 13, a volume that failed its restore
test and the retry, lives in longhorn_failed_restores_logic.py. Split from the I/O shell
(host-side kubectl reads): this stays stdlib-only, takes every clock reading and file read as an
argument, and is unit-testable without a cluster. `now_s` is always injected rather than read from
`time.time()` here, so a test can pin it. The upgrade gate
(`deploy_tools/runbook_gates_lib/longhorn_upgrade.py`) judges a backup by the same functions.

The messages are matched by tests and greps, and by an operator reading
`journalctl -t longhorn-backup-health`.

- Every `{int(duration / N)}` below (hours/days rendered into a message) uses true division then
  `int()`, which truncates toward zero. Floor division (`//`) would render a small negative
  duration (clock skew between this host and the kube-apiserver) as `-1h` instead of `0h`.
- `rfc3339_to_epoch()` is permissive: `.status.snapshotCreatedAt` is a plain Longhorn-authored
  string with no format guarantee, and rejecting a sub-second timestamp would be a false RED.
"""

import datetime as _dt
import re
from collections.abc import Sequence
from dataclasses import dataclass

from . import longhorn_backups
from .longhorn_backups import rfc3339_to_epoch
from .longhorn_objects import LonghornVolume

# The longest a volume with no backup at all is graced, in any tier: a daily volume's longest
# wait for its first run (24h) plus 6h. The longhorn-seed job seeds a weekly volume well inside
# it, so a weekly volume that passes it was held back or its seed failed.
NO_COPY_GRACE_S = 30 * 3600

_STAMP_RE = re.compile(r"[0-9]+")


def first_run_after(from_s: float, hhmm: str | None, dow: str) -> int:
    """Epoch of the first scheduled run strictly after `from_s`.

    The job fires at `hhmm` (H:MM, LOCAL time — matching the shell's unqualified `date`) on
    weekday `dow` (0-6, 0=Sunday) or every day (`dow == "*"`). Returns 0 if it cannot be
    computed — mirrors first_run_after() in longhorn-backup-health.sh.j2 exactly, including its
    8-day search bound. `hhmm=None` (the I/O layer's signal for "the cron spec couldn't be
    parsed") takes the same 0-returning path as a malformed string, so one bad schedule never
    raises.
    """
    if hhmm is None:
        return 0
    try:
        hh, mm = hhmm.split(":")
        hh, mm = int(hh), int(mm)
    except ValueError:
        return 0
    for day in range(8):
        try:
            probe_dt = _dt.datetime.fromtimestamp(from_s + day * 86400)  # noqa: DTZ006 (local time, deliberately — see docstring)
            probe_dt = probe_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except ValueError, OverflowError, OSError:
            continue
        probe_s = int(probe_dt.timestamp())
        if probe_s <= from_s:
            continue
        # Python's isoweekday(): Monday=1 .. Sunday=7. `% 7` maps Sunday to 0, matching `date +%w`.
        if dow == "*" or str(probe_dt.isoweekday() % 7) == dow:
            return probe_s
    return 0


def check_target_availability(targets: dict[str, dict]) -> list[tuple[int, str]]:
    """Whether Longhorn marks each armed backup target available.

    The mark is Longhorn's reading from the target's last sync, which with polling off can be
    days old. So a pass says the store is armed, and only a False says something is wrong.

    `targets` is {name: {"raw": <status.available string, incl. any error text>, "reason":
    <status.conditions[0].message, truncated, empty when the target has none>}}, built by the
    I/O layer in BACKUP_TARGETS order from one BackupTarget list (armed targets only — a
    disarmed target, one whose live URL is blank, is left out and named in the verdict).
    """
    problems = []
    for name, info in targets.items():
        raw = info.get("raw", "")
        if raw != "true":
            reason = info.get("reason") or ""
            problems.append((1, f"backup target {name} unavailable: {reason or raw}"))
    return problems


def newest_completed(backup_items: list[dict]) -> dict[str, float]:
    """Each volume's newest completed backup, as the epoch its snapshot was taken."""
    newest: dict[str, float] = {}
    for backup in longhorn_backups.completed(longhorn_backups.from_items(backup_items)):
        at_s = rfc3339_to_epoch(backup.created)
        if at_s is not None:
            newest[backup.volume] = max(at_s, newest.get(backup.volume, at_s))
    return newest


def failed_backups(backup_items: list[dict], cutoff_s: float) -> list[tuple[str, str]]:
    """`(backup name, volume)` of each Error backup created after `cutoff_s`, not yet replaced.

    A failed backup is replaced once a newer backup of its volume completed. The volume is ""
    when the Backup names none.
    """
    newest = newest_completed(backup_items)
    failed = []
    for item in backup_items:
        status = item.get("status") or {}
        if status.get("state") != "Error":
            continue
        meta = item.get("metadata") or {}
        created_s = rfc3339_to_epoch(meta.get("creationTimestamp") or "")
        if created_s is None or not (created_s > cutoff_s):
            continue
        vol = (meta.get("labels") or {}).get("backup-volume") or ""
        if vol and newest.get(vol, 0.0) > created_s:
            continue
        failed.append((meta.get("name") or "", vol))
    return failed


def check_errored_backups(
    backup_items: list[dict], cutoff_s: float, error_max_age_hours: int
) -> tuple[int, str] | None:
    """`backup_items` is `.items` of the backup list (`longhorn_backups.LIST_ARGS`)."""
    names = [
        f"{name} ({vol or 'volume unknown'})"
        for name, vol in failed_backups(backup_items, cutoff_s)
    ]
    if not names:
        return None
    return 2, f"backups that failed in the last {error_max_age_hours}h: " + ", ".join(
        names
    )


@dataclass(frozen=True)
class Tier:
    """One backup tier.

    Attributes:
        name: how a message names it.
        group: the RecurringJob group whose `enabled` label puts a volume in it.
        job: the RecurringJob that backs it up.
        max_age_s: the oldest its newest copy may be.
    """

    name: str
    group: str
    job: str
    max_age_s: float

    def holds(self, volume: LonghornVolume) -> bool:
        return volume.labels.get(longhorn_backups.group_label(self.group)) == "enabled"


def backup_tiers(max_age_s: float, weekly_max_age_s: float) -> list[Tier]:
    """The daily tier, then the weekly shards."""
    shards = [
        longhorn_backups.weekly_shard_group(shard)
        for shard in range(longhorn_backups.WEEKLY_SHARDS)
    ]
    return [
        Tier(
            "daily",
            longhorn_backups.DEFAULT_GROUP,
            longhorn_backups.DAILY_JOB,
            max_age_s,
        ),
        *(
            Tier(f"weekly-d{shard}", group, group, weekly_max_age_s)
            for shard, group in enumerate(shards)
        ),
    ]


class TierResult:
    """What `check_tier` counts, over every tier it is called for."""

    def __init__(self) -> None:
        self.members = 0
        self.uncovered: list[str] = []
        self.checked = 0
        self.suppressed = 0
        self.graced_new = 0
        self.graced_new_vols: list[str] = []
        self.graced_seeded = 0
        self.graced_seeded_vols: list[str] = []


def check_tier(
    result: TierResult,
    tier: Tier,
    volumes: Sequence[LonghornVolume],
    completed: Sequence[longhorn_backups.Backup],
    disarmed_targets: set[str],
    now_s: float,
) -> None:
    """Judges each of `volumes` that `tier` holds, adding to `result`.

    A volume is covered while its newest completed backup from the tier's own job is within the
    tier's age limit. It joined its tier at the later of its creation and its tier-since stamp.
    A volume with no backup from the job since then is graced rather than uncovered: for the
    tier's age limit from the join when it holds a copy from elsewhere, and for NO_COPY_GRACE_S
    when it holds none at all.
    """
    for volume in volumes:
        if not tier.holds(volume):
            continue
        result.members += 1
        claim = "/".join(volume.pvc)
        target = volume.backup_target or longhorn_backups.B2_TARGET
        if target in disarmed_targets:
            result.suppressed += 1
            continue

        copies = [c for c in completed if c.volume == volume.name and c.created]
        latest = max(
            (c.created for c in copies if c.job == tier.job),
            key=longhorn_backups.stamp_order,
            default=None,
        )
        joined_s = max(
            rfc3339_to_epoch(volume.created) or 0,
            rfc3339_to_epoch(volume.tier_since) or 0,
        )
        latest_s = rfc3339_to_epoch(latest) if latest is not None else None
        if latest is None or (latest_s is not None and latest_s < joined_s):
            grace_s = tier.max_age_s if copies else NO_COPY_GRACE_S
            if joined_s > 0 and now_s < joined_s + grace_s:
                if copies:
                    result.graced_seeded += 1
                    result.graced_seeded_vols.append(claim)
                else:
                    result.graced_new += 1
                    result.graced_new_vols.append(claim)
                continue
        if latest is None:
            result.uncovered.append(f"{claim} ({tier.name}, no backup from {tier.job})")
            continue

        result.checked += 1
        if not latest_s:
            result.uncovered.append(f"{claim} ({tier.name}, unparseable timestamp)")
        elif now_s - latest_s > tier.max_age_s:
            hours = int((now_s - latest_s) / 3600)
            result.uncovered.append(f"{claim} ({tier.name}, {hours}h)")


def uncovered_problem(result: TierResult) -> tuple[int, str] | None:
    """The problem `result` amounts to, after `check_tier` ran for every tier.

    No volume in any tier is one too: an empty volume list, or a cluster that lost its tier
    labels, would otherwise check nothing and read green.
    """
    if not result.members:
        return 1, "no volume is in a backup tier, so no backup is checked"
    if not result.uncovered:
        return None
    return 3, "backed-up volumes stale or missing: " + ", ".join(result.uncovered)


def check_restore_drill(
    stamp_content: str | None,
    stamp_path: str,
    now_s: float,
    max_age_s: float,
    max_age_days: int,
) -> tuple[int, str] | None:
    """Whether the restore drill's last success is fresh enough.

    `stamp_content` is the drill's `last-success` epoch with any trailing newline stripped, or
    None when the drill has never recorded one. `stamp_path` names where it was read from.
    """
    if stamp_content is None:
        return (
            3,
            f"no restore drill has ever succeeded (no {stamp_path}) — backups are unproven",
        )
    if not _STAMP_RE.fullmatch(stamp_content):
        return (
            3,
            "restore-drill stamp content is not a valid timestamp — "
            "treating the restore path as unproven",
        )
    drill_at = int(stamp_content)
    age_s = now_s - drill_at
    if age_s > max_age_s:
        return (
            3,
            f"last successful restore drill was {int(age_s / 86400)}d ago "
            f"(limit {max_age_days}d)",
        )
    return None


def check_restore_coverage(
    candidates: list[str],
    seen: dict[str, float],
    success: dict[str, str],
    now_s: float,
    coverage_slack_days: int,
    *,
    seen_default: float | None = None,
) -> tuple[int, str] | None:
    """Which restore-drill candidates have gone too long unproven.

    `candidates` is the drill's published eligible-volume list (one per line, order preserved).
    `seen`/`success` map a candidate to its join-marker mtime / success-stamp content (already
    newline-stripped), present only when that file exists and was readable.

    `seen_default` is the seen time of a candidate with no `seen` entry. The ConfigMap arm passes
    the ConfigMap's creationTimestamp, so such a candidate is flagged once the window passes; the
    directory arm passes None, and such a candidate is skipped.

    Candidates with no seen entry at all are reported at once, whichever arm. The drill writes a
    seen entry for every candidate in the run that publishes the list, so an empty set means the
    drill's state did not persist. The guard reads `seen` before `seen_default` fills it, or the
    ConfigMap arm could never trip it.
    """
    cand_n = len(candidates)
    if cand_n == 0:
        return None
    if not seen:
        return (
            3,
            f"restore-drill state did not persist: {cand_n} candidate(s) and no seen entry — "
            "check 8 cannot judge rotation coverage",
        )
    coverage_max_s = (cand_n + coverage_slack_days) * 86400

    unproven = []
    for cand in candidates:
        seen_at = seen.get(cand, seen_default)
        if seen_at is None:
            continue
        if not (now_s - seen_at > coverage_max_s):
            continue
        cand_at_raw = success.get(cand)
        ok = False
        if cand_at_raw is not None and _STAMP_RE.fullmatch(cand_at_raw):
            ok = now_s - int(cand_at_raw) <= coverage_max_s
        if not ok:
            unproven.append(cand)

    if not unproven:
        return None
    return (
        3,
        f"volume(s) not restore-proven in {int(coverage_max_s / 86400)}d: "
        + ", ".join(unproven),
    )


def check_restore_drill_oversize(
    excluded: list[tuple[str, int]],
) -> tuple[int, str] | None:
    """Names each backed-up volume the drill's actualSize cap keeps out of the rotation.

    Check 8 iterates only the drill's candidates, and the drill writes those AFTER the cap, so a
    volume that grows past it leaves the rotation and check 8 together. `excluded` is the
    drill's `excluded_oversize` file as (name, actualSize bytes) pairs. Same severity as check 8:
    both mean "a backed-up volume is not being restore-proven".
    """
    if not excluded:
        return None
    return (
        3,
        "volume(s) over the restore-drill actualSize cap, never drilled: "
        + ", ".join(f"{name} ({size / 2**30:.2f} GiB)" for name, size in excluded),
    )


def check_restore_drill_nopvc(excluded: list[str]) -> tuple[int, str] | None:
    """Names each backed-up volume the drill skips because no PVC is bound to it.

    The drill restores into a PVC in the source namespace, so a volume with an empty
    `kubernetesStatus.pvcName` is never a candidate and would leave check 8 unreported.
    `excluded` is the drill's `excluded_nopvc` file. Same severity as the oversize check.
    """
    if not excluded:
        return None
    return (
        3,
        "backed-up volume(s) with no bound PVC, never drilled "
        "(rebind, delete, or move to no-backup): " + ", ".join(excluded),
    )


def build_verdict(
    problems: list[tuple[int, str]],
    *,
    backup_targets: list[str],
    disarmed_targets: list[str],
    checked: int,
    suppressed: int,
    graced_new: int,
    graced_new_vols: list[str],
    graced_seeded: int,
    graced_seeded_vols: list[str],
) -> tuple[str, str, str]:
    """Returns (status, msg, push_msg).

    `msg` is the full unranked, semicolon-joined problem list (or the green summary) — what the
    journal line carries. `push_msg` is what actually goes to Healthchecks: on a DOWN
    verdict, the single highest-severity problem plus a count of the rest, so triage isn't glued
    to a long tail (see add()'s rank scale in the shell script).
    """
    if not problems:
        disarmed_note = ""
        if disarmed_targets:
            disarmed_note = f" — DISARMED: {' '.join(disarmed_targets)} ({suppressed} volume(s) not checked)"
        graced_note = ""
        if graced_new:
            graced_note += (
                f" — {graced_new} volume(s) awaiting their first scheduled backup, "
                f"no offsite copy at all: {', '.join(graced_new_vols)}"
            )
        if graced_seeded:
            graced_note += (
                f" — {graced_seeded} volume(s) seeded but not yet in rotation, "
                f"no backup from their tier's job yet: {', '.join(graced_seeded_vols)}"
            )
        targets_str = " ".join(backup_targets) if backup_targets else "none"
        msg = (
            f"backup target(s) {targets_str} armed, "
            f"{checked} backed-up volume(s) covered across daily+weekly"
            f"{disarmed_note}{graced_note}"
        )
        return "up", msg, msg

    # One line per problem, whatever the check put in it. A kubectl error carries its own
    # newlines, and the wrapper reads the verdict off ONE stdout line: an embedded newline
    # leaves the `(+N more ...)` tail as the last line, which the wrapper rejects as an
    # unrecognized status.
    problems = [(rank, " ".join(text.split())) for rank, text in problems]
    msg = "; ".join(text for _, text in problems)
    ranked = sorted(problems, key=lambda p: p[0])
    top = ranked[0][1]
    rest = len(problems) - 1
    push_msg = (
        f"{top} (+{rest} more: see journalctl -t longhorn-backup-health)"
        if rest > 0
        else top
    )
    return "down", msg, push_msg
