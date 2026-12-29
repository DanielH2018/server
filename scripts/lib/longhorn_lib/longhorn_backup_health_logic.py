"""Pure decision core for the Longhorn backup-plane heartbeat (longhorn_backup_health.py).

Ported verbatim from longhorn-backup-health.sh.j2's eight `add()` checks. Checks 9 and 10 —
the trim's and the B2 Object Lock sweep's evidence and liveness — live in longhorn_cron_evidence_logic.py
under the same contract. Check 11, the weekly
volumes a RecurringJob skipped, lives in longhorn_skipped_volumes_logic.py. Check 12, k3s's
S3 etcd snapshots, lives in longhorn_etcd_s3_logic.py. Check 13, a volume that failed its restore
test and the retry, lives in longhorn_failed_restores_logic.py. Split from
the I/O shell (host-side kubectl reads, stamp-file reads): this
stays stdlib-only, takes every clock reading and file read as an argument, and is unit-testable
without a cluster. `now_s` is always injected rather than read from `time.time()` here, so a test
can pin it.

Every function below corresponds to one numbered check in the original script's comments, and the
message text is copied character-for-character except where the fourth divergence below says
otherwise — several are matched by downstream tests/greps and by an operator's muscle memory
reading `journalctl -t longhorn-backup-health`.

Three deliberate divergences from the shell, found by the 2026-09-04 review and left as-is
rather than made byte-identical:
- Every `{int(duration / N)}` below (hours/days rendered into a message) uses true division then
  `int()`, which truncates toward zero exactly like bash's `$(( duration / N ))` — NOT floor
  division (`//`), which rounds a small negative duration (clock skew between this host and the
  kube-apiserver) down to `-1h` instead of `0h`.
- `rfc3339_to_epoch()` is intentionally more permissive than the jq/`date -d` pipeline it
  replaces: `.status.snapshotCreatedAt` is a plain Longhorn-authored string with no format
  guarantee, and rejecting a sub-second timestamp here would be a false RED, not a caught bug.
- Ranks and thresholds are unchanged from the shell; only parsing tolerance was widened.
"""

import datetime as _dt
import re
from collections.abc import Collection, Mapping

from lib.k8s_conditions import NO_CONDITION, ConditionStatus, parse_conditions

from . import longhorn_backups
from .longhorn_backups import rfc3339_to_epoch

# 6h slack after a volume's first scheduled run before it is called uncovered. Hardcoded in the
# original script too (`GRACE_SLACK_S=$(( 6 * 3600 ))`), not templated.
GRACE_SLACK_S = 6 * 3600

# The longest a volume with no backup at all is graced, in any tier: a daily volume's longest
# wait for its first run (24h) plus the slack. The longhorn-seed job seeds a weekly volume well
# inside it, so a weekly volume that passes it was held back or its seed failed.
NO_COPY_GRACE_S = 24 * 3600 + GRACE_SLACK_S

_STAMP_RE = re.compile(r"[0-9]+")


def first_run_after(from_s: float, hhmm: str | None, dow: str) -> int:
    """Epoch of the first scheduled run strictly after `from_s`.

    The job fires at `hhmm` (H:MM, LOCAL time — matching the shell's unqualified `date`) on
    weekday `dow` (0-6, 0=Sunday) or every day (`dow == "*"`). Returns 0 if it cannot be
    computed — mirrors first_run_after() in longhorn-backup-health.sh.j2 exactly, including its
    8-day search bound. `hhmm=None` (the I/O layer's signal for "the cron spec couldn't be
    parsed") takes the same 0-returning path as a malformed string. A caller passing None gets
    the grace disabled for that volume rather than an exception, which is the point — see
    check_tier().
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


# ── check 1: is the backup store reachable? ──────────────────────────────────────────────────


def check_target_availability(targets: dict[str, dict]) -> list[tuple[int, str]]:
    """Whether each armed backup target reports available.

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


# ── check 2: has anything landed recently? ───────────────────────────────────────────────────


def check_freshness(
    newest_ts: str | None, now_s: float, max_age_s: float, max_age_hours: int
) -> tuple[tuple[int, str] | None, float]:
    """Whether the newest backup is fresh enough, as (problem_or_None, age_s).

    `newest_ts` is the snapshotCreatedAt of `longhorn_backups.newest` across every Backup:
    the latest instant, not the last string, so mixed offsets cannot pick an older one.
    """
    if not newest_ts:
        return (1, "no backups exist"), 0
    newest_s = rfc3339_to_epoch(newest_ts)
    if newest_s is None:
        return (1, f"unparseable backup timestamp: {newest_ts}"), 0
    age_s = now_s - newest_s
    if age_s > max_age_s:
        return (
            1,
            f"newest backup is {int(age_s / 3600)}h old (limit {max_age_hours}h)",
        ), age_s
    return None, age_s


# ── check 3: did a backup reach Error state? ─────────────────────────────────────────────────


def _newest_completed(backup_items: list[dict]) -> dict[str, float]:
    """Each volume's newest completed backup, as the epoch its snapshot was taken."""
    newest: dict[str, float] = {}
    for backup in longhorn_backups.completed(longhorn_backups.from_items(backup_items)):
        at_s = rfc3339_to_epoch(backup.created)
        if at_s is not None:
            newest[backup.volume] = max(at_s, newest.get(backup.volume, at_s))
    return newest


def check_errored_backups(
    backup_items: list[dict], cutoff_s: float, error_max_age_hours: int
) -> tuple[int, str] | None:
    """`backup_items` is `.items` of the backup list (`longhorn_backups.LIST_ARGS`).

    A failed backup is not reported once a newer backup of its volume completed.
    """
    newest = _newest_completed(backup_items)
    names = []
    for item in backup_items:
        status = item.get("status") or {}
        if status.get("state") != "Error":
            continue
        created_s = rfc3339_to_epoch(
            (item.get("metadata") or {}).get("creationTimestamp") or ""
        )
        if created_s is None or not (created_s > cutoff_s):
            continue
        meta = item.get("metadata") or {}
        vol = (meta.get("labels") or {}).get("backup-volume")
        if vol and newest.get(vol, 0.0) > created_s:
            continue
        names.append(f"{meta.get('name')} ({vol or 'volume unknown'})")
    if not names:
        return None
    return 2, f"backups that failed in the last {error_max_age_hours}h: " + ", ".join(
        names
    )


# ── check 4: is every backed-up volume covered? ──────────────────────────────────────────────


class TierResult:
    """Accumulator matching the global bash vars check_tier() mutates across every call."""

    def __init__(self) -> None:
        self.uncovered: list[str] = []
        self.checked = 0
        self.suppressed = 0
        self.graced_new = 0
        self.graced_new_vols: list[str] = []
        self.graced_seeded = 0
        self.graced_seeded_vols: list[str] = []


def check_tier(
    result: TierResult,
    rows: list[tuple[str, str, str, str, str]],
    coverage_rows: list[tuple[str, str, str]],
    max_age_s: float,
    tier: str,
    job: str,
    run_hhmm: str | None,
    dow: str,
    disarmed_targets: set[str],
    now_s: float,
) -> None:
    """Ports check_tier() from the shell, mutating `result` in place.

    check_tier() is called once per backup tier (daily and the 7 weekly shards) and
    every call shares the same global counters in the original script, which is what makes
    UNCOVERED/CHECKED/etc. fleet-wide totals rather than per-tier ones.

    `rows` is (volume, creationTimestamp, namespace/pvcName, backupTargetName, tier-since) for
    the volumes this tier's label selector matches. tier-since is the `homelab/tier-since`
    annotation longhorn-reconcile stamps when it moves a volume into a tier, or empty.
    `coverage_rows` is (volumeName, snapshotCreatedAt, RecurringJob) across every Completed Backup, shared
    unfiltered across every tier.

    A volume joined its tier at the later of its creation and its tier-since stamp. Until the
    tier job's first run after that, plus GRACE_SLACK_S, a volume with no backup from the job, or
    only backups older than the join, is graced rather than uncovered. A volume with no backup
    from any job is graced for NO_COPY_GRACE_S at most, however far off its tier's run is.
    """
    for vol, created, claim, target, tier_since in rows:
        if not vol:
            continue
        target = target or longhorn_backups.B2_TARGET
        if target in disarmed_targets:
            result.suppressed += 1
            continue

        latest_candidates = [
            ts for (v, ts, j) in coverage_rows if v == vol and ts and j == job
        ]
        latest = (
            max(latest_candidates, key=longhorn_backups.stamp_order)
            if latest_candidates
            else None
        )

        joined_s = max(
            rfc3339_to_epoch(created) or 0, rfc3339_to_epoch(tier_since) or 0
        )
        latest_s = rfc3339_to_epoch(latest) if latest is not None else None
        if latest is None or (latest_s is not None and latest_s < joined_s):
            first_run_s = (
                first_run_after(joined_s, run_hhmm, dow) if joined_s > 0 else 0
            )
            has_copy = any(v == vol and ts for (v, ts, _job) in coverage_rows)
            grace_ends_s = first_run_s + GRACE_SLACK_S
            if not has_copy:
                grace_ends_s = min(grace_ends_s, joined_s + NO_COPY_GRACE_S)
            if joined_s > 0 and first_run_s > 0 and now_s < grace_ends_s:
                if has_copy:
                    result.graced_seeded += 1
                    result.graced_seeded_vols.append(claim)
                else:
                    result.graced_new += 1
                    result.graced_new_vols.append(claim)
                continue
        if latest is None:
            result.uncovered.append(f"{claim} ({tier}, no backup from {job})")
            continue

        result.checked += 1
        if not latest_s:
            result.uncovered.append(f"{claim} ({tier}, unparseable timestamp)")
        elif now_s - latest_s > max_age_s:
            hours = int((now_s - latest_s) / 3600)
            result.uncovered.append(f"{claim} ({tier}, {hours}h)")


def uncovered_problem(result: TierResult) -> tuple[int, str] | None:
    if not result.uncovered:
        return None
    return 3, "backed-up volumes stale or missing: " + ", ".join(result.uncovered)


# ── check 5: is the daily backup count outgrowing B2's transaction budget? ──────────────────


def compute_recent_backups(
    rows: list[tuple[str, str, str]], r2_volumes: set[str], day_ago_s: float
) -> tuple[int, int]:
    """Returns (RECENT_N, RECENT_BYTES) for backups created in the last 24h.

    `rows` is (volumeName, snapshotCreatedAt, size) across every Backup, counting only volumes
    NOT routed to R2 (see the script's own comment on why: R2 spends Cloudflare's allowance,
    not B2's).
    """
    n = 0
    total = 0
    for vol, created, size in rows:
        if not created:
            continue
        if vol in r2_volumes:
            continue
        created_s = rfc3339_to_epoch(created)
        if created_s is None or created_s < day_ago_s:
            continue
        n += 1
        # Mirrors `$(( RECENT_BYTES + ${SIZE:-0} ))`: bash arithmetic treats a non-numeric SIZE
        # as 0 rather than raising, and `.status.size` is a plain string Longhorn writes with no
        # format guarantee — int() must fail the same way it fails open, not crash the reader.
        try:
            total += int(size) if size else 0
        except ValueError:
            pass
    return n, total


def check_recent_budget(
    recent_n: int, recent_bytes: int, budget: int
) -> tuple[int, str] | None:
    if recent_n <= budget:
        return None
    mib = recent_bytes // 1048576
    return (
        4,
        f"{recent_n} backups in 24h exceeds the {budget} budget ({mib} MiB) — Longhorn's share "
        "of B2's transaction cap; cut backup scope or raise the cap before it 403s",
    )


# ── check 6: did the JOB fail, rather than the backup? ───────────────────────────────────────


# Longhorn labels each RecurringJob's Jobs with the job's name.
_RECURRING_JOB_LABEL = "recurring-job.longhorn.io"


def check_failed_jobs(
    job_items: list[dict],
    backup_items: list[dict],
    volumes_by_job: Mapping[str, Collection[str]],
    cutoff_s: float,
    error_max_age_hours: int,
) -> tuple[int, str] | None:
    """`job_items` is `.items` from `kubectl get jobs.batch -o json`.

    A failed job is not reported once every volume of its RecurringJob has a backup that
    completed after the failure. `volumes_by_job` maps a backup RecurringJob to its volumes;
    a job it does not name, such as the trim, is reported.
    """
    newest = _newest_completed(backup_items)
    names = []
    for item in job_items:
        failed = parse_conditions(item).get("Failed", NO_CONDITION)
        if failed.status is not ConditionStatus.TRUE:
            continue
        at = (
            failed.last_transition
            or (item.get("metadata") or {}).get("creationTimestamp")
            or ""
        )
        at_s = rfc3339_to_epoch(at)
        if at_s is None or not (at_s > cutoff_s):
            continue
        meta = item.get("metadata") or {}
        job = (meta.get("labels") or {}).get(_RECURRING_JOB_LABEL, "")
        volumes = volumes_by_job.get(job)
        if volumes and all(newest.get(vol, 0.0) > at_s for vol in volumes):
            continue
        names.append(meta.get("name") or "")
    if not names:
        return None
    return (
        2,
        f"backup job(s) that failed in the last {error_max_age_hours}h: "
        + ", ".join(names),
    )


# ── check 7: do the backups actually restore? ────────────────────────────────────────────────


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


# ── check 8: is every volume covered by the restore-drill rotation? ─────────────────────────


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


# ── final verdict assembly ───────────────────────────────────────────────────────────────────


def build_verdict(
    problems: list[tuple[int, str]],
    *,
    backup_targets: list[str],
    disarmed_targets: list[str],
    age_s: float,
    checked: int,
    recent_n: int,
    daily_backup_budget: int,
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
                f"first scheduled run pending: {', '.join(graced_seeded_vols)}"
            )
        targets_str = " ".join(backup_targets) if backup_targets else "none"
        msg = (
            f"backup target(s) {targets_str} available, newest backup {int(age_s / 3600)}h old, "
            f"{checked} backed-up volume(s) covered across daily+weekly, {recent_n} B2 backup(s)"
            f"/24h (budget {daily_backup_budget}){disarmed_note}{graced_note}"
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
