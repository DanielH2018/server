#!/usr/bin/env python3
"""Delete Longhorn Backup objects that no RecurringJob will ever prune.

DRY RUN BY DEFAULT, in every mode. Pass --apply to delete, and --apply-deleted-volumes to
delete every completed backup whose volume no longer exists, with a job label or without one
(the strays mode only). Nothing may
schedule it (tests/longhorn/test_longhorn_reap_never_scheduled.py), because the safe-to-delete set depends on live
state this script can check but cannot guarantee will still hold a week from now. See
longhorn_reap_lib/logic.py for FLOOR 1 (never delete a volume's last recovery point) and why it
shipped inoperative the first time.

TWO MODES, ONE SELECTION LAYER. Every Backup CR deletion in this repo selects in
longhorn_reap_lib/logic.py (the strays mode) or longhorn_reap_lib/selection.py (the hand-made
mode), where each selection is a plain function over parsed JSON and each floor is provable
against a fixture.

  --mode strays          (the default) backups some job made that no job will prune now, because
                         the volume changed tier. FLOOR 1 keeps a volume's last recovery point,
                         FLOOR 2 the newest stray per volume.
  --mode hand-made       backups with no job label, made by hand or seeded without one, that
                         are older than their volume's oldest labelled backup, once the volume
                         holds at least --seed-floor Completed backups that carry a
                         RecurringJob label. Narrow with --claim to pace the spend.

WHY AN UNLABELLED BACKUP NEEDS A MODE OF ITS OWN. It carries no RecurringJob label, so no job's
`retain` counts it and no job prunes it. The strays mode leaves it alone too while its volume
exists: a backup with no job label reads as the current tier's own. A labelled seed is its
job's to prune.

THE PROBLEM. Longhorn enforces a RecurringJob's `retain: N` only as a side effect of that job
executing against a volume currently in its `groups:`. When a volume moves tier -- the daily
group to a weekday shard, or to no-backup -- the job that made its existing backups stops
selecting it, and so can never prune them again. They are stranded by construction. There is no
global backup GC and no backup-target-level cleanup.

THE OTHER FLOOR IS COST, AND THE DRY RUN DOES NOT SHOW IT. Every deletion here goes through
Longhorn, and each Longhorn backup deletion walks the volume's whole block tree -- about 1.28
LISTs per stored block (backupstore deltablock.go:1496-1510). LIST is a Backblaze Class C
transaction against a free-tier 2,500/day. Measured 2026-08-17: seven reapable strays across
three volumes came to ~3,640 Class C -- 1.5x the entire daily cap. Before --apply, check the
day's remaining headroom on the Backblaze console's Caps & Alerts page.

HOW MANY DELETIONS ONE RUN MAKES. Every mode is capped by --max-deletions, defaulting to
MAX_DELETIONS_DEFAULT, and --apply plus --apply-deleted-volumes count against it together. Over
the cap the run refuses before deleting anything rather than stopping partway, so the operator
re-decides against the day's headroom instead of discovering the cap as a wall of 403s
mid-loop. A large backlog is meant to be reaped across several days.

ONE CAP FOR EVERY MODE, CALIBRATED ON THE MOST EXPENSIVE. MAX_DELETIONS_DEFAULT comes from the
strays mode's ~520 Class C per deletion. A small backup is cheaper, so a sweep of small ones
that would fit inside a day's cap still refuses at four and asks for a higher `--max-deletions`
deliberately. A per-mode cap table would be the wrong trade: the cap
exists so a human reads the day's headroom before a bulk deletion, and the refusal prints the
Class C estimate it is refusing.

HOW A DELETE IS BOUNDED. `--timeout` is the SERVER-side wait kubectl honours, and the client cap
on each kubectl call sits above it, so the client never fires first and turns a delete that is
still running into a false FAILED. Neither bound cancels anything: kubectl has already issued the
DELETE, and exceeding `--timeout` only gives up WAITING for the finalizer.

WHY A FAILED `kubectl get volumes` ABORTS HERE rather than falling through with an EMPTY
`existing_volumes`: every completed backup would read as orphaned and become a
candidate under --apply-deleted-volumes. Aborting explicitly on a failed read refuses instead
of silently reclassifying every backup as belonging to a deleted volume.

Run from the repo root on a k3s host. The dry run reads through the read-only kubeconfig:
    uv run python scripts/backup/longhorn_reap.py
        [--mode hand-made [--claim wg-easy-config] [--seed-floor 2]]
Deleting needs the root-only k3s kubeconfig, so run the same interpreter under sudo. A refused
--apply prints that command, with every flag it was given:
    sudo .venv/bin/python -B scripts/backup/longhorn_reap.py --apply
        [--mode hand-made] [--apply-deleted-volumes] [--max-deletions N]

Read the dry run, then re-run the same command with --apply.
"""

import argparse
import shlex
import sys
from dataclasses import dataclass

from lib.cli_help import ArgumentParser, answer_help
from backup.longhorn_reap_lib import logic, selection
from lib.kubectl import MissingKubectl
from lib.longhorn_lib.longhorn_objects import LonghornVolume
from lib.operator_kubectl import Kubectl, KubectlFailed, for_mode

SCRIPT = "scripts/backup/longhorn_reap.py"
NAMESPACE = "longhorn-system"
DELETE_TIMEOUT_S = 120
CLIENT_TIMEOUT_S = DELETE_TIMEOUT_S + 30
# Each deletion costs ~520 Class C against a 2,500/day free tier, so four is the most that fits in a
# day.
MAX_DELETIONS_DEFAULT = 4
CLASS_C_PER_DELETION = 520

STRAYS_MODE = "strays"
HAND_MADE_MODE = "hand-made"
MODES = (STRAYS_MODE, HAND_MADE_MODE)


def _delete_bucket(label: str, rows: list, kubectl: Kubectl) -> None:
    """Delete every Backup CR in `rows`, stopping at the FIRST failure.

    A caller that kept going after a failure would delete under a kubeconfig or cluster state
    that had just proven unreliable.

    Raises:
        KubectlFailed: a delete failed; the message says how many went before it.
    """
    print("deleting %s..." % label)
    for deleted, (name, _vol, _created, _job) in enumerate(rows):
        try:
            kubectl(
                "-n",
                NAMESPACE,
                "delete",
                logic.longhorn_backups.RESOURCE,
                name,
                "--ignore-not-found",
                "--timeout=%ds" % DELETE_TIMEOUT_S,
            )
        except KubectlFailed as err:
            raise KubectlFailed(
                "delete FAILED for %s after %d deletion(s) — stopping: %s"
                % (name, deleted, str(err)[:400])
            ) from err
    print("deleted %d %s." % (len(rows), label))


@dataclass
class Args:
    """One parsed command line.

    Attributes:
      mode: which set of Backup CRs to select, one of MODES.
      apply: delete the mode's own bucket.
      apply_deleted: delete the strays mode's orphaned bucket as well.
      max_deletions: the cap across both buckets.
      claim: the PVC the hand-made mode selects within.
      seed_floor: how many job-labelled Completed backups a volume must hold before its
        hand-made backup is surplus. None until the hand-made mode resolves it to
        SEED_FLOOR_DEFAULT, so an explicitly-passed floor can be refused in the strays mode.
    """

    mode: str = STRAYS_MODE
    apply: bool = False
    apply_deleted: bool = False
    max_deletions: int = MAX_DELETIONS_DEFAULT
    claim: str = ""
    seed_floor: int | None = None


def _positive_int(raw: str) -> int:
    try:
        count = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError("expects an integer, got: %s" % raw) from None
    if count < 1:
        raise argparse.ArgumentTypeError("must be at least 1, got: %d" % count)
    return count


def _pvc_name(raw: str) -> str:
    if not raw:
        raise argparse.ArgumentTypeError("needs a PVC name")
    return raw


def _parse_args(argv: list[str]) -> Args:
    """Parse argv into an `Args`; a bad command line exits 64 through `parser.error`.

    A flag that belongs to another mode is an error rather than a silent no-op: `--claim`
    ignored in the strays mode would read as "this run was scoped to one claim" while reaping
    every stray in the cluster.
    """
    parser = ArgumentParser(
        prog="longhorn_reap.py",
        allow_abbrev=False,
        example="longhorn_reap.py --mode hand-made --claim wg-easy-config",
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--apply-deleted-volumes", dest="apply_deleted", action="store_true"
    )
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--claim", type=_pvc_name, metavar="PVC")
    parser.add_argument("--max-deletions", type=_positive_int, metavar="N")
    parser.add_argument("--seed-floor", type=_positive_int, metavar="N")
    # The namespace is an `Args`, so its field defaults stand for every flag left off.
    args = parser.parse_args(argv, namespace=Args())

    if args.apply_deleted and args.mode != STRAYS_MODE:
        parser.error(
            "--apply-deleted-volumes is the %s mode's flag: it deletes backups whose volume no "
            "longer exists, and this run is --mode %s" % (STRAYS_MODE, args.mode)
        )
    if args.claim and args.mode == STRAYS_MODE:
        parser.error(
            "--claim selects within the %s mode; the %s mode reaps every stray it finds."
            % (HAND_MADE_MODE, STRAYS_MODE)
        )
    if args.seed_floor is not None and args.mode != HAND_MADE_MODE:
        parser.error(
            "--seed-floor is the %s mode's floor; this run is --mode %s"
            % (HAND_MADE_MODE, args.mode)
        )
    return args


def _print_dry_run(args: Args, buckets: list[tuple[str, list, bool]]) -> None:
    """Say what an --apply would delete, what it would cost, and the next step, in three lines.

    The cost paragraph is the reason this prints at all: the reapable list reads as cheap
    because it is short, while the spend is per stored block, so the deletion cost has to
    survive someone reading only this output. The flag table is in `--help`; a 20-line
    banner on every dry run buries the count. ENFORCED:
    scripts/backup/tests/test_longhorn_reap_backups_modes_cli.py
    ::test_every_modes_dry_run_names_its_candidate_and_cost_and_deletes_nothing
    """
    if args.mode == STRAYS_MODE:
        print(
            "dry run — %d stray(s) and %d orphan(s) would be deleted."
            % (len(buckets[0][1]), len(buckets[1][1]))
        )
    else:
        print(
            "dry run — %d %s would be deleted in the %s mode."
            % (len(buckets[0][1]), buckets[0][0], args.mode)
        )
    print(
        "COST: ~1.28 Class C per stored block against a 2,500/day free tier; seven strays cost "
        "~3,640 on 2026-08-17. Check Backblaze's Caps & Alerts page before --apply."
    )
    print(
        "next: --apply deletes this mode's bucket, capped at --max-deletions (default %d, "
        "~%s Class C); --help lists the other flags."
        % (MAX_DELETIONS_DEFAULT, f"{MAX_DELETIONS_DEFAULT * CLASS_C_PER_DELETION:,}")
    )


def _items(kubectl: Kubectl, what: str, *args: str) -> list[dict]:
    """The items of one `kubectl get ... -o json`, named `what` in a refusal.

    Raises:
        ReapAbort: the read failed, or its body is not an item list. An empty list here would
            read as a cluster with nothing to protect.
    """
    try:
        body = kubectl("-n", NAMESPACE, *args)
    except KubectlFailed as err:
        raise logic.ReapAbort("ABORT: could not read the %s: %s" % (what, err)) from err
    items, problem = logic.parse_kubectl_json_items(body, what)
    if problem:
        raise logic.ReapAbort("ABORT: %s" % problem)
    return items


def reap(args: Args, kubectl: Kubectl) -> None:
    """Select the mode's backups, print them, and delete the buckets `args` applies.

    Raises:
        ReapAbort: an input is unusable, a floor refuses, or the deletions pass the cap.
            Nothing was deleted.
        KubectlFailed: a delete failed.
    """
    recurringjobs = _items(
        kubectl, "RecurringJob list", "get", "recurringjobs.longhorn.io", "-o", "json"
    )
    volumes = [
        LonghornVolume.from_item(item)
        for item in _items(
            kubectl, "volume list", "get", "volumes.longhorn.io", "-o", "json"
        )
    ]
    owner = logic.job_owner_map(volumes, logic.recurringjob_group_to_job(recurringjobs))
    existing = logic.existing_volume_set(volumes)
    abort = logic.abort_reason(
        len(volumes),
        len(owner),
        recurringjob_count=len(recurringjobs),
        volumes_with_group_label=logic.volumes_with_group_label(volumes),
    )
    if abort:
        raise logic.ReapAbort(abort)
    backups = _items(kubectl, "backup list", *logic.longhorn_backups.LIST_ARGS)

    if args.mode == STRAYS_MODE:
        result = logic.classify_backups(backups, owner, existing)
        logic.print_bucket("kept by a floor", result.kept)
        logic.print_bucket("reapable", result.candidates)
        logic.print_bucket("orphaned (volume deleted)", result.orphaned)
        buckets = [
            ("stray backup(s)", result.candidates, args.apply),
            ("orphaned backup(s)", result.orphaned, args.apply_deleted),
        ]
    else:
        floor = (
            selection.SEED_FLOOR_DEFAULT if args.seed_floor is None else args.seed_floor
        )
        hand_made = selection.select_hand_made(
            backups, existing, claim=args.claim, floor=floor
        )
        logic.print_bucket("kept", hand_made.kept)
        logic.print_bucket(
            "superseded by %d rotation backup(s)" % floor, hand_made.superseded
        )
        buckets = [("superseded hand-made backup(s)", hand_made.superseded, args.apply)]
        # A floor refuses in a dry run too, so the dry run says whether an apply would be allowed.
        if hand_made.refusal:
            raise logic.ReapAbort(hand_made.refusal)

    if not any(enabled for _label, _rows, enabled in buckets):
        _print_dry_run(args, buckets)
        return

    planned = sum(len(rows) for _label, rows, enabled in buckets if enabled)
    if planned > args.max_deletions:
        raise logic.ReapAbort(
            "REFUSING: %d deletion(s) requested, over the --max-deletions cap of %d. At the "
            "~%d Class C measured per deletion that is ~%s against a 2,500/day free tier. "
            "Reap the backlog across several days, or check Backblaze's Caps & Alerts page and "
            "pass --max-deletions %d to override deliberately."
            % (
                planned,
                args.max_deletions,
                CLASS_C_PER_DELETION,
                f"{planned * CLASS_C_PER_DELETION:,}",
                planned,
            )
        )
    for label, rows, enabled in buckets:
        if enabled:
            _delete_bucket(label, rows, kubectl)


def main(argv: list[str], kubectl: Kubectl | None = None) -> int:
    """Run one command line; `kubectl` is the cluster boundary a test replaces."""
    answer_help(__doc__, argv)
    args = _parse_args(argv)
    try:
        kubectl = kubectl or for_mode(
            args.apply or args.apply_deleted,
            shlex.join([SCRIPT, *argv]),
            timeout=CLIENT_TIMEOUT_S,
        )
        reap(args, kubectl)
    except (logic.ReapAbort, KubectlFailed, MissingKubectl) as err:
        print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
