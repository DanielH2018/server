"""Pure decision core of `longhorn_reap.py`: the strays classifier and the shared pieces.

The entry point reads Longhorn objects with `kubectl get ... -o json`, parses the volume list
into `longhorn_objects.LonghornVolume` records, and hands them and the other parsed `.items`
lists to the classifier below, which is a plain function over records, lists and sets — no
subprocess, no kubectl, no jsonpath. That is what makes FLOOR 1 (and every other floor here)
provable with a fixture instead of read off a dry-run line. A jsonpath read cannot replace the
parsed one: kubectl jsonpath does not iterate a MAP-valued field, so `{range}` over the labels
emits the whole label object as one token and the ownership map comes back empty. FLOOR 1 then
stands down and a dry run prints `0 reapable`, which reads as "nothing to do".

Stdlib only. Imported by `longhorn_reap.py`, which does the kubectl reads and writes and the
printing, and by selection.py beside it.
"""

import json
import os
import sys
from dataclasses import dataclass, field
from collections.abc import Mapping
from typing import Protocol

from lib.longhorn_lib.longhorn_objects import LonghornVolume
from lib.longhorn_lib import longhorn_backups


# Printed as the job of an orphaned backup that no job made.
NO_JOB_LABEL = "<no job label>"


def parse_kubectl_json_items(text: str, what: str) -> tuple[list, str]:
    """Parse a `kubectl get ... -o json` body into its `.items` list, or an error.

    A malformed body raises `ValueError` from `json.loads`, caught below. A WELL-FORMED but
    non-object body (`kubectl` occasionally prints a bare `null` -- an empty CRD list on some
    server versions) parses cleanly and then raises `AttributeError: 'NoneType' object has no
    attribute 'get'` on the `.get("items", [])` a caller would do inline: a traceback where
    every other unreadable-input case here prints `ABORT: unparseable ...`. Folding both
    failure shapes into the same (items, error) return is what closes that gap. Returns
    (items, "") on success, ([], message) on failure; `what` names the object being read for
    the message, e.g. "volume list".
    """
    try:
        doc = json.loads(text)
    except ValueError as e:
        return [], "unparseable %s: %s" % (what, e)
    if not isinstance(doc, dict):
        return [], "unparseable %s: expected a JSON object, got %s" % (
            what,
            type(doc).__name__,
        )
    return doc.get("items", []), ""


def parse_int_env(name: str, raw: str) -> tuple[int, str]:
    """Parse an environment-sourced integer knob, or a friendly error naming it.

    The entry point reads integer knobs from env vars an operator may set by hand
    (`LONGHORN_REAP_DELETE_TIMEOUT_S`, say). A bare `int(os.environ.get(...))` at module scope raises an uncaught `ValueError`
    before `main()` is ever reached, so the operator sees a traceback rather than which knob was
    bad. A caller parses the raw string lazily, inside `main()`, so this can print `ABORT: ...`
    and exit like every other refusal instead. Returns (value, "") on success, (0, message) on
    failure.
    """
    try:
        return int(raw), ""
    except ValueError:
        return 0, "%s expects an integer, got: %s" % (name, raw)


# Keeps the client subprocess cap above kubectl's server-side --timeout, so a running delete is
# never reported FAILED.
DELETE_TIMEOUT_MARGIN_S = 30


@dataclass(frozen=True)
class ReapConfig:
    """The integer knobs the entry point reads from the environment, parsed once in `main()`.

    Attributes:
      kubectl_timeout_s: the subprocess cap on each kubectl read.
      delete_timeout_s: kubectl's server-side `--timeout` on each delete, in whole seconds.
    """

    kubectl_timeout_s: int
    delete_timeout_s: int

    @property
    def delete_subprocess_timeout_s(self) -> int:
        """The client-side cap on one delete, which outlives the server-side wait."""
        return self.delete_timeout_s + DELETE_TIMEOUT_MARGIN_S


# (field, env var, default) for each ReapConfig knob.
_REAP_ENV = (
    ("kubectl_timeout_s", "LONGHORN_REAP_KUBECTL_TIMEOUT_S", "30"),
    ("delete_timeout_s", "LONGHORN_REAP_DELETE_TIMEOUT_S", "120"),
)


def parse_reap_config(environ: Mapping[str, str] | None = None) -> ReapConfig:
    """The reaper's env knobs, read from `environ` (default `os.environ`).

    Raises:
      ValueError: a knob is not an integer; the message names the first such knob.
    """
    environ = os.environ if environ is None else environ
    values = {}
    for field_name, var, default in _REAP_ENV:
        values[field_name], err = parse_int_env(var, environ.get(var, default))
        if err:
            raise ValueError(err)
    return ReapConfig(**values)


def print_bucket(header: str, rows: list, none_msg: str = "(none)") -> None:
    """Print one report section.

    A `len(row) == 3` row is a kept-by-a-floor record `(name, vol, reason)`; anything else is a
    candidate/orphaned record `(name, vol, created, job)`.
    """
    print("== %s ==" % header)
    if not rows:
        print("  %s" % none_msg)
    else:
        for row in rows:
            if len(row) == 3:
                name, vol, reason = row
                print("  %s  %s  (%s)" % (name, vol, reason))
            else:
                name, vol, created, job = row
                print("%s %s %s %s" % (name, vol, created, job))
    print()


def readonly_kubeconfig_refusal(
    needs_admin: bool, readonly_kubeconfig: str
) -> str | None:
    """None when a dry run may proceed; the ABORT message otherwise."""
    if needs_admin or readonly_kubeconfig:
        return None
    return (
        "LONGHORN_REAP_READONLY_KUBECONFIG is not set, and a dry run must not silently "
        "fall through to whatever KUBECONFIG the caller's shell already has -- run as "
        "root, that would be the admin kubeconfig. Set it to your ~/.kube/config, or pass "
        "--apply / --apply-deleted-volumes to use the admin kubeconfig explicitly."
    )


def sudo_hint(entry_point: str) -> str:
    """The command that re-runs `entry_point` with --apply under sudo, on this interpreter.

    The interpreter is the one running now, not `python3` on root's PATH: under `uv run` it is
    the repo venv's pinned Python, while root's `python3` is the distro one. `-B` keeps a root
    run from writing root-owned `__pycache__` files into the checkout.
    """
    return f"sudo {sys.executable} -B {os.path.abspath(entry_point)} --apply"


class ReapAbort(RuntimeError):
    """A classifier refused to run because its ownership inputs are unusable.

    Carries the `abort_reason` message. Raised rather than returned because the two
    classifiers return a bucketed result and every empty bucket reads as "nothing to do" --
    the exact shape the module docstring's incident had. An entry point should catch this,
    print it and exit non-zero.
    """


def abort_reason(
    volume_count: int = 0,
    owner_count: int | None = None,
    *,
    recurringjob_count: int | None = None,
    volumes_with_group_label: int | None = None,
    backup_count: int = 0,
) -> str | None:
    """None when the ownership lookup is usable; an ABORT message otherwise.

    Three independent refusals, each keyed only on the counts its own caller supplies. Every
    count a caller cannot honestly produce is left out, and its rule stays inert: `owner_count`
    and `recurringjob_count` default to None rather than 0 so an omitted count never reads as
    "counted zero", and the two int counts default to 0 so an omitted one never trips a `> 0`.

    1. Volumes exist but none resolved an owner (`volume_count`, `owner_count`). Every volume
       in this cluster carries exactly one recurring-job group label, so an empty ownership map
       while volumes exist means the lookup broke -- and a broken lookup is indistinguishable
       from "nothing is stranded" in a classifier's output. Refuse rather than silently let
       every floor below run disarmed, which is what the jsonpath bug did.
    2. No volumes at all, but backups exist (`volume_count`, `backup_count`). A `kubectl get
       volumes` that succeeds with zero items -- a wrong namespace, a context with no Longhorn,
       an RBAC that lists nothing rather than erroring -- makes every completed backup fail the
       `vol not in existing_volumes` test in `classify_backups`, so the whole backup set
       lands in `.orphaned` and `--apply-deleted-volumes` deletes it with no floor. Zero
       volumes AND zero backups is the only honestly empty cluster, and stays clean.
    3. Volumes carry a group label but no RecurringJob CRs exist (`recurringjob_count`,
       `volumes_with_group_label`). `job_owner_map` records an entry for every volume that
       carries a group label REGARDLESS of whether that group resolved to a real RecurringJob,
       so an empty RecurringJob list (owner_count == volume count, every value "") passes rule
       1 silently, and FLOOR 1 then keeps every stray: `0 reapable` over a broken read.
    """
    if volume_count > 0 and owner_count == 0:
        return (
            "ABORT: %d volume(s) exist but none has a resolvable recurring-job group.\n"
            "The ownership lookup is broken; every floor below depends on it. Refusing to "
            "continue." % volume_count
        )
    if volume_count == 0 and backup_count > 0:
        return (
            "ABORT: %d backup(s) exist but the volume list is empty. Every one of them would "
            "classify as orphaned and be deleted under --apply-deleted-volumes. An empty "
            "volume list is a broken read, not an empty cluster. Refusing to continue."
            % backup_count
        )
    if recurringjob_count == 0 and (volumes_with_group_label or 0) > 0:
        return (
            "ABORT: %d volume(s) carry a recurring-job group label but no RecurringJob CRs "
            "were found. The group-to-job map is empty, so no volume has a current tier and "
            "every stray would read as kept. Refusing to continue."
            % volumes_with_group_label
        )
    return None


def resolve_kubeconfig(
    *,
    needs_admin: bool,
    admin_readable: bool,
    admin_path: str,
    readonly_path: str,
    sudo_hint: str,
) -> tuple[str | None, str | None]:
    """Choose which kubeconfig a run should use, or refuse. Returns (path, error).

    A delete-capable run (--apply / --apply-deleted-volumes) needs the admin kubeconfig: the
    read-only ServiceAccount used for the dry-run path returns Forbidden on every delete, and
    without a return-code check that reads as a clean run that deleted nothing -- the shape
    documented in the module docstring's sibling incident. `error` set means refuse to run;
    `path` is None only when `error` is set or when the caller supplies no readonly_path.
    """
    if needs_admin:
        if not admin_readable:
            return None, (
                "deleting needs the admin kubeconfig at %s, which is root-only.\n"
                "Re-run as: %s" % (admin_path, sudo_hint)
            )
        return admin_path, None
    return (readonly_path or None), None


def parse_rfc3339_epoch(stamp: str) -> float | None:
    """Seconds since the epoch for a Kubernetes timestamp, or None if unparseable.

    Delegates the actual parsing to `longhorn_backups.rfc3339_to_epoch`.

    Bash's fallback on a failed parse was `|| echo 0`, so CREATED_EPOCH==0 was its sentinel for
    "unparseable" -- indistinguishable, in bash, from a real 1970-01-01 timestamp, which no
    Longhorn object legitimately carries. Matched here, on top of the shared parser: an epoch
    that comes back exactly 0 is treated as unparseable too, not as "very old". The shared
    parser deliberately does not bake this in, since not every caller wants it.
    """
    if not isinstance(stamp, str) or not stamp:
        return None
    epoch = longhorn_backups.rfc3339_to_epoch(stamp)
    return None if epoch == 0 else epoch


class Dated(Protocol):
    """A record with a volume and a creation time: what `newest_first` orders by."""

    @property
    def name(self) -> str: ...
    @property
    def volume(self) -> str: ...
    @property
    def created(self) -> str: ...


def newest_first[R: Dated](records: list[R]) -> list[R]:
    """Sort by volume ascending, then creation time descending, then name ascending.

    Time is `longhorn_backups.stamp_order`, the instant a stamp names rather than its text,
    so a mixed-offset stamp cannot jump the newest-first order. A stamp that does not parse
    sorts as the oldest.

    Three stable sorts, least-significant first: `sort -t'|' -k2,2 -k3,3r` only pins volume
    ascending and time descending explicitly; GNU sort breaks a remaining tie (same volume,
    same creation time) by falling back to whole-line comparison, and since both fields already
    agree, that reduces to the NAME field ascending -- the first thing the line differs on.
    Sorting by name first, then time descending, then volume last (each stable) reproduces
    that priority order without a composite key.
    """
    by_name = sorted(records, key=lambda r: r.name)
    by_time = sorted(
        by_name,
        key=lambda r: longhorn_backups.stamp_order(r.created),
        reverse=True,
    )
    return sorted(by_time, key=lambda r: r.volume)


def existing_volume_set(volumes: list[LonghornVolume]) -> set[str]:
    return {v.name for v in volumes if v.name}


@dataclass
class BackupClassification:
    # (name, volume, reason)
    kept: list[tuple[str, str, str]] = field(default_factory=list)
    # (name, volume, created, job)
    candidates: list[tuple[str, str, str, str]] = field(default_factory=list)
    orphaned: list[tuple[str, str, str, str]] = field(default_factory=list)


def classify_backups(
    backups: list[dict], owner: dict[str, str], existing_volumes: set[str]
) -> BackupClassification:
    """Sort backups into kept-by-a-floor, reapable, and orphaned (volume deleted).

    `owner` is `job_owner_map`'s volume -> job. A volume whose group names no job holds `""`,
    which no backup's label equals, so FLOOR 1 keeps all its backups.

    A `Completed` backup whose volume is gone is orphaned, with a RecurringJob label or without
    one, because no job and no other mode deletes it.

    On a live volume, a `Completed` backup with no RecurringJob label is a hand-triggered probe:
    it is neither current nor stranded, so BOTH the counting pass and the classification pass
    skip it outright. Skipping it in the counting pass is FLOOR 1's precondition -- counting it would
    let one probe backup stand in as proof the current tier is producing backups, which is
    exactly how FLOOR 1 was disarmed on wg-easy-config (see the module docstring).

    A backup with no NAME or no `.status.volumeName` is skipped before anything else, matching
    bash's `[[ -z "$NAME" || -z "$VOL" ]] && continue` -- without it a completed backup with an
    empty volumeName lands in `.orphaned` (empty string is never in `existing_volumes`) and gets
    deleted under --apply-deleted-volumes for an association that was never real.

    Raises:
      ReapAbort: `existing_volumes` is empty while completed backups exist -- `abort_reason`'s
        rule 2, checked here rather than in the entry point because the entry point reads the
        backup list only after its own `abort_reason` call.
    """
    valid = [b for b in longhorn_backups.from_items(backups) if b.name and b.volume]
    completed = longhorn_backups.completed(valid)

    abort = abort_reason(
        volume_count=len(existing_volumes), backup_count=len(completed)
    )
    if abort:
        raise ReapAbort(abort)

    current_tier_count: dict[str, int] = {}
    for backup in completed:
        if backup.job and backup.job == owner.get(backup.volume, ""):
            current_tier_count[backup.volume] = (
                current_tier_count.get(backup.volume, 0) + 1
            )

    result = BackupClassification()
    seen_floor: set[str] = set()
    for b in newest_first(completed):
        name, vol, created, job = b.name, b.volume, b.created, b.job

        if vol not in existing_volumes:
            result.orphaned.append((name, vol, created, job or NO_JOB_LABEL))
            continue

        if not job:
            continue  # hand-made on a live volume: the hand-made mode's

        if job == owner.get(vol, ""):
            continue  # produced by the job that still owns this volume: current, not stranded

        if current_tier_count.get(vol, 0) == 0:
            result.kept.append((name, vol, "current tier has produced no backup"))
            continue

        if parse_rfc3339_epoch(created) is None:
            # An unparseable stamp sorts oldest, so it would fall through to `.candidates` on an
            # unknown age; keep it instead.
            result.kept.append((name, vol, "unparseable snapshotCreatedAt"))
            continue

        if vol not in seen_floor:
            seen_floor.add(vol)
            result.kept.append((name, vol, "newest stray, kept as a floor"))
            continue

        result.candidates.append((name, vol, created, job))

    return result


def recurringjob_group_to_job(recurringjobs: list[dict]) -> dict[str, str]:
    """RecurringJob CR group -> job name, e.g. `default` -> `daily-backup`."""
    mapping: dict[str, str] = {}
    for rj in recurringjobs:
        job = (rj.get("metadata") or {}).get("name")
        if not job:
            continue
        for group in (rj.get("spec") or {}).get("groups") or []:
            mapping[group] = job
    return mapping


def job_owner_map(
    volumes: list[LonghornVolume], group_job: dict[str, str]
) -> dict[str, str]:
    """Volume name -> the job that owns it now, via its group label and the RecurringJob CR.

    The indirection is load-bearing. A volume's label records its GROUP; a backup
    records the JOB that made it. The `default`
    group's job is `daily-backup`, so comparing label-suffix to job name directly would report
    every daily-tier volume's own current backups as stranded.

    A volume with no group label is ABSENT from this map. A group naming no RecurringJob CR,
    such as `no-backup`, gets `""`.
    """
    owner: dict[str, str] = {}
    for v in volumes:
        if not v.name or v.group is None:
            continue
        owner[v.name] = group_job.get(v.group, "")
    return owner


def volumes_with_group_label(volumes: list[LonghornVolume]) -> int:
    """How many volumes carry a recurring-job group label at all.

    Feeds `abort_reason`'s RecurringJob-list check (rule 3): `job_owner_map` records an
    entry for every one of these volumes even when `group_job` is empty (the value is just
    `""`), so `owner_count` alone can't tell "the RecurringJob list came back empty" from
    "every group resolved fine".
    """
    return sum(1 for v in volumes if v.group is not None)
