#!/usr/bin/env python3
"""Longhorn backup-plane heartbeat — the cluster-reading half of longhorn-backup-health.sh.

Reads the cluster through the read-only ServiceAccount kubeconfig, the restore drill's stamp
ConfigMap among it, and k3s's config drop-in. Then prints one tab-separated line, `up<TAB>msg` or `down<TAB>msg`, for the
wrapper to write as its check textfile, which a Prometheus rule reads. It never exits nonzero on a bad verdict: a DOWN is data to
report, not a crash. This file does the I/O,
longhorn_backup_health_logic.py holds every threshold and decides up-or-down, and the split is
what makes the decisions unit-testable without a cluster.

Runs on daniel-box via `uv run --no-project --python <pin>` (host_python_version in
estate/vars.yml). The Healthchecks.io ping key stays in the templated wrapper, which
sources it from an 0640 env file at runtime, and never appears here.

Usage: longhorn_backup_health.py   (takes no arguments; -h/--help prints this text)

Not run by hand: /usr/lib/homelab/longhorn-backup-health.sh (rendered from
templates/longhorn-backup-health.sh.j2, a timer every 10 minutes) exports every setting and
calls it. It refuses to start unless the shim exported all of them: LONGHORN_BACKUP_NAMESPACE,
LONGHORN_BACKUP_KUBECTL, LONGHORN_BACKUP_KUBECTL_TIMEOUT_S, the LONGHORN_*_MAX_AGE_HOURS
thresholds, LONGHORN_RESTORE_DRILL_* (namespace and ages),
and LONGHORN_ETCD_DROP_IN.

It takes no arm flag and no schedule from the shim. Each backup target's arm state comes from the
cluster: a blank `spec.backupTargetURL` is a disarmed target. The run times and retain counts
check 13 reads come from the live RecurringJobs. Both are one list call each, so the reader
reports what the cluster holds, whichever tool wrote it: Flux, through the `longhorn-backup` tag,
or an operator's break-glass. No baked copy of a flag or a schedule can disagree with it. A target
that carries the reconcile-disabled annotation is a
problem the reader reports, never a disarm.
Prints `up<TAB>msg` or `down<TAB>msg` and exits 0. Ahead of that line it prints one
`detail<TAB><class>` line per problem class the run found, a fixed slug naming the check
section (`_ProblemClasses`), which the wrapper writes as a `homelab_check_detail` series, and
one `log<TAB><message>` line per message for the wrapper to write to the unit's journal. Check 13
also prints one `failed-restore<TAB><pvc><TAB><days>` line per volume, which the wrapper writes as
a `homelab_restore_failed_days_left` series; -1 days are unknown.
"""

import json
import os
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append("/usr/lib/homelab")
import host_lib
from lib.longhorn_lib import longhorn_backup_health_logic as logic
from lib.longhorn_lib import longhorn_backups as backups
from lib.longhorn_lib import longhorn_cluster_state as cluster_state
from lib.longhorn_lib import longhorn_etcd_s3_logic as etcd_s3
from lib.longhorn_lib import longhorn_failed_restores_logic as restores
from lib.longhorn_lib import longhorn_restore_drill_stamps as drill_stamps
from lib.longhorn_lib.longhorn_objects import LonghornVolume


def _require_env(name: str) -> str:
    """Value of a required, shim-templated env var — raises SystemExit naming it if unset.

    Every LONGHORN_* var read below is unconditionally exported by
    longhorn-backup-health.sh.j2; there is no value for a Longhorn threshold this reader could
    make up that is safer than refusing to guess. A hardcoded fallback here would let a
    template edit that dropped one `export` line, or an install that skipped the copy,
    silently substitute a stale or wrong constant instead of the shim's actual setting — a wrong
    verdict with nothing in the output naming the cause. Exiting nonzero instead makes the shim's
    already-existing "reader failed" path (longhorn-backup-health.sh.j2) report it, which names
    the missing variable rather than pushing a plausible-looking but silently-wrong UP or DOWN.
    """
    value = os.environ.get(name)
    if value is None:
        raise SystemExit(
            f"required env var {name} is not set (should be exported by the shim)"
        )
    return value


def _require_int_env(name: str) -> int:
    raw = _require_env(name)
    try:
        return int(raw)
    except ValueError:
        raise SystemExit(f"env var {name}={raw!r} is not an integer") from None


NAMESPACE = _require_env("LONGHORN_BACKUP_NAMESPACE")
KUBECTL_BIN = _require_env("LONGHORN_BACKUP_KUBECTL")
TIMEOUT = _require_int_env("LONGHORN_BACKUP_KUBECTL_TIMEOUT_S")

kubectl = host_lib.kubectl_runner(KUBECTL_BIN, NAMESPACE, TIMEOUT)

MAX_AGE_HOURS = _require_int_env("LONGHORN_BACKUP_MAX_AGE_HOURS")
WEEKLY_MAX_AGE_HOURS = _require_int_env("LONGHORN_WEEKLY_BACKUP_MAX_AGE_HOURS")
ERROR_MAX_AGE_HOURS = _require_int_env("LONGHORN_BACKUP_ERROR_MAX_AGE_HOURS")
# The drill's stamp ConfigMap lives in the drill's namespace, so it gets its own runner.
DRILL_NAMESPACE = _require_env("LONGHORN_RESTORE_DRILL_NAMESPACE")
drill_kubectl = host_lib.kubectl_runner(KUBECTL_BIN, DRILL_NAMESPACE, TIMEOUT)
DRILL_MAX_AGE_DAYS = _require_int_env("LONGHORN_RESTORE_DRILL_MAX_AGE_DAYS")
DRILL_COVERAGE_SLACK_DAYS = _require_int_env(
    "LONGHORN_RESTORE_DRILL_COVERAGE_SLACK_DAYS"
)
# Check 12's drop-in. The schedule and the arm state are read from it each run.
ETCD_DROP_IN = Path(_require_env("LONGHORN_ETCD_DROP_IN"))

MAX_AGE_S = MAX_AGE_HOURS * 3600
WEEKLY_MAX_AGE_S = WEEKLY_MAX_AGE_HOURS * 3600


class _ProblemClasses:
    """The problem classes a run found, each named by the check section that added a problem.

    A class is a fixed slug, never message text: the wrapper writes each as the `detail` label of
    one `homelab_check_detail` series, and the alert fires once per label value, so a label that
    carried an age or a count would open a new alert on every run.

    Every failed cluster read is one class, `backup-list`, so a dead API server opens one alert.
    """

    def __init__(self, problems: list[tuple[int, str]]) -> None:
        self._problems = problems
        self._seen = 0
        self.names: list[str] = []

    def _name(self, name: str) -> None:
        if name not in self.names:
            self.names.append(name)

    def close(self, name: str) -> None:
        """Names every problem added since the previous close as class `name`."""
        if len(self._problems) > self._seen:
            self._name(name)
        self._seen = len(self._problems)

    def read_failed(self, message: str) -> None:
        """Adds a failed cluster read at rank 1, in the class they all share.

        Rank 1 (the scale in logic.build_verdict's docstring) puts a fetch failure behind
        "backup target unavailable" for the push slot and ahead of everything else.
        """
        self._problems.append((1, message))
        self._seen += 1
        self._name("backup-list")


# DECIDED: a kubectl fetch that fails is a DOWN with a reason, not an empty result, because an empty
# result makes an API-server timeout or RBAC drift read as a healthy backup plane.
def _fetch_items(classes: _ProblemClasses, what: str, *args: str) -> list[dict] | None:
    """`.items` from a kubectl `-o json` fetch, or None having added a problem.

    The body is checked structurally rather than by catching ValueError alone: `json.loads`
    accepts the literal `null` and returns None, so a truncated or empty-but-successful read
    would reach `.get("items")` as an AttributeError instead of a verdict.
    """
    rc, out = kubectl(*args)
    if rc != 0:
        detail = out.strip()[:160] or "(no output)"
        classes.read_failed(f"{what} fetch failed (rc={rc}): {detail}")
        return None
    try:
        body = json.loads(out)
    except ValueError:
        body = None
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list):
        detail = out.strip()[:160] or "(empty)"
        classes.read_failed(f"{what} fetch returned an unparseable body: {detail}")
        return None
    return items


def _fetch_targets(classes: _ProblemClasses) -> dict[str, dict] | None:
    """Every BackupTarget by name, from one list call, or None having added a problem.

    DECIDED: a failed list, or a list that lacks a target, is a rank-1 problem and never a
    disarm, because a blank URL, the one deliberate disarm, can only be read off an object that
    came back. ADR-0007, *Consequences*, has the monitor's side.
    """
    items = _fetch_items(
        classes, "backup target list", "get", "backuptargets.longhorn.io", "-o", "json"
    )
    return None if items is None else cluster_state.targets_by_name(items)


def _fetch_recurring_jobs(classes: _ProblemClasses) -> list[dict]:
    """Every RecurringJob from one list call, or an empty list having added a problem."""
    return (
        _fetch_items(
            classes,
            "recurring job list",
            "get",
            "recurringjobs.longhorn.io",
            "-o",
            "json",
        )
        or []
    )


def _fetch_volumes(classes: _ProblemClasses) -> list[LonghornVolume] | None:
    items = _fetch_items(
        classes, "volume list", "get", "volumes.longhorn.io", "-o", "json"
    )
    return None if items is None else [LonghornVolume.from_item(i) for i in items]


def _fetch_drill_stamps(
    classes: _ProblemClasses,
) -> drill_stamps.DrillStamps | None:
    """The drill's stamps for checks 7, 8 and 13, or None having added a problem.

    An absent ConfigMap, or one with no `last-success`, reads as a drill that has never passed,
    and check 7 reports it. A failed read is a failed fetch like every other here, and the three
    checks are skipped.
    """
    rc, out = drill_kubectl(*drill_stamps.CONFIGMAP_GET_ARGS)
    if rc != 0:
        detail = out.strip()[:160] or "(no output)"
        classes.read_failed(
            f"restore-drill stamp ConfigMap fetch failed (rc={rc}): {detail}"
        )
        return None
    try:
        doc = drill_stamps.parse_configmap(out)
    except ValueError:
        detail = out.strip()[:160] or "(empty)"
        classes.read_failed(
            f"restore-drill stamp ConfigMap fetch returned an unparseable body: {detail}"
        )
        return None
    return drill_stamps.from_configmap(doc, DRILL_NAMESPACE)


def _log(message: str) -> None:
    """Prints one `log<TAB><message>` line, which the wrapper writes to the unit's journal.

    Not stderr: the wrapper reads the reader's stderr as a failure signal. Newlines are
    flattened, because the wrapper reads stdout line by line and drops an untagged line.
    """
    print("log\t" + message.replace("\n", " | "), flush=True)


def _check_restore_drill(
    problems: list[tuple[int, str]], stamps: drill_stamps.DrillStamps, now_s: float
) -> None:
    """Check 7 (freshness), check 8 (rotation coverage) and the oversize and no-PVC checks."""
    drill_problem = logic.check_restore_drill(
        stamps.last_success,
        stamps.where,
        now_s,
        DRILL_MAX_AGE_DAYS * 86400,
        DRILL_MAX_AGE_DAYS,
    )
    coverage_problem = logic.check_restore_coverage(
        stamps.candidates,
        stamps.seen,
        stamps.success,
        now_s,
        DRILL_COVERAGE_SLACK_DAYS,
        seen_default=stamps.seen_default,
    )
    oversize_problem = logic.check_restore_drill_oversize(stamps.excluded_oversize)
    nopvc_problem = logic.check_restore_drill_nopvc(stamps.excluded_nopvc)
    for problem in (drill_problem, coverage_problem, oversize_problem, nopvc_problem):
        if problem:
            problems.append(problem)


def _check_etcd_s3_snapshot(
    problems: list[tuple[int, str]], classes: _ProblemClasses, now_s: float
) -> float | None:
    """Check 12; returns the newest S3 snapshot's age, or None when it has no reading."""
    allowed_s = etcd_s3.allowed_age_s(ETCD_DROP_IN.read_text)
    if isinstance(allowed_s, tuple):
        problems.append(allowed_s)
        return None
    items = _fetch_items(classes, "etcd snapshot list", *etcd_s3.LIST_ARGS)
    if items is None:
        return None
    snapshot_problem, age_s = etcd_s3.check_newest_snapshot(items, allowed_s, now_s)
    if snapshot_problem:
        problems.append(snapshot_problem)
    return age_s


def main(now: float | None = None) -> int:
    """Run the checks and print the up/down<TAB>msg verdict.

    `now` is the epoch every age is measured from; the cron leaves it None and reads the
    clock. A test hands one in so its fixtures date against a fixed epoch rather than the
    suite's own runtime — through this argument, not an env var, so nothing in the
    production environment can shift what the script thinks the time is.
    """
    now_s = time.time() if now is None else now

    problems: list[tuple[int, str]] = []
    classes = _ProblemClasses(problems)

    # The arm state is the live URL: blank is disarmed (`cluster_state.watch_plan` has the rule).
    targets = _fetch_targets(classes)
    backup_targets, disarmed_targets, plan_problems = cluster_state.watch_plan(targets)
    problems += plan_problems
    listed = targets or {}
    problems += logic.check_target_availability(
        {name: listed[name] for name in backup_targets if name in listed}
    )
    classes.close("targets")

    recurring_jobs = _fetch_recurring_jobs(classes)

    # On a failed fetch the checks that read the list are skipped rather than fed an empty one.
    backup_items = _fetch_items(classes, "backup list", *backups.LIST_ARGS)
    completed = backups.completed(backups.from_items(backup_items or []))

    # Check 3: errored backups.
    if backup_items is not None:
        errored_problem = logic.check_errored_backups(
            backup_items, now_s - ERROR_MAX_AGE_HOURS * 3600, ERROR_MAX_AGE_HOURS
        )
        if errored_problem:
            problems.append(errored_problem)
    classes.close("errored-backups")

    # Check 4: per-tier coverage.
    result = logic.TierResult()
    tiers = logic.backup_tiers(MAX_AGE_S, WEEKLY_MAX_AGE_S)
    volumes = _fetch_volumes(classes)
    if volumes is not None and backup_items is not None:
        for tier in tiers:
            logic.check_tier(
                result, tier, volumes, completed, set(disarmed_targets), now_s
            )
        uncovered_problem = logic.uncovered_problem(result)
        if uncovered_problem:
            problems.append(uncovered_problem)
    classes.close("tier-coverage")

    # Checks 7, 8 and 13: the restore drill, from one store.
    stamps = _fetch_drill_stamps(classes)
    if stamps is not None:
        _check_restore_drill(problems, stamps, now_s)
    classes.close("restore-drill")

    failed_restores = []
    if stamps is not None:
        # Check 13's map from a PVC name, which the drill's stamps use, to its volume. It is
        # empty when a list was not read, and the check then reports the days as unknown.
        volume_by_pvc = {
            volume.pvc[1]: volume.name
            for volume in volumes or []
            if any(tier.holds(volume) for tier in tiers)
        }
        failed_restores = restores.failed_restores(
            stamps,
            volume_by_pvc if backup_items is not None else {},
            completed,
            cluster_state.job_retains_by_name(recurring_jobs),
            cluster_state.run_times(cluster_state.job_crons_by_name(recurring_jobs)),
            now_s,
        )
    failed_restores_problem = restores.problem(failed_restores)
    if failed_restores_problem:
        problems.append(failed_restores_problem)
    classes.close("failed-restore")

    # Check 12: k3s's native etcd snapshots reach S3.
    etcd_age_s = _check_etcd_s3_snapshot(problems, classes, now_s)
    classes.close("etcd-s3")

    status, msg, push_msg = logic.build_verdict(
        problems,
        backup_targets=backup_targets,
        disarmed_targets=disarmed_targets,
        checked=result.checked,
        suppressed=result.suppressed,
        graced_new=result.graced_new,
        graced_new_vols=result.graced_new_vols,
        graced_seeded=result.graced_seeded,
        graced_seeded_vols=result.graced_seeded_vols,
    )
    if status == "up" and etcd_age_s is not None:
        msg += f", newest S3 etcd snapshot {int(etcd_age_s / 3600)}h old"
        push_msg = msg

    # Log the FULL verdict before printing the ranked one, so a DOWN leaves a journalctl trail.
    _log(f"status={status} {msg}")

    for name in classes.names:
        print(f"detail\t{name}")
    for volume in failed_restores:
        days = -1 if volume.days_left is None else volume.days_left
        print(f"failed-restore\t{volume.pvc}\t{days}")
    print("%s\t%s" % (status, push_msg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
