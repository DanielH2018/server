"""The hand-made backup selection: the Backup CRs with no job label.

Companion to logic.py beside it, which holds the strays classifier and the shared pieces
both reapers use. The selection has exactly one implementation, and it is this one.

It answers a different question from `classify_backups`, over a population that function
deliberately skips on a live volume. There `classify_backups` works on Completed backups that
CARRY a RecurringJob label, because its subject is a tier move: a backup some job made, which
no job will prune now. This reads the Completed set WHOLE, because its subject is a backup no job
made: one triggered by hand from the Longhorn UI or kubectl, or a seed made without a label.
No job's `retain` counts it, and the strays mode reads it as the current tier's own.

TWO DIFFERENT FLOORS, not one. The strays reaper's FLOOR 1 asks whether THIS volume's current
tier has produced a backup. This one asks whether the volume holds `floor` Completed backups
that DO carry a job label, and whether the backup is older than the oldest of them. What the
two share is parsed-JSON selection, the entry point's deletion cap, and its kubeconfig and
delete transport.

Stdlib only. Imported by backups.py beside it, the `longhorn_reap.py backups` subcommand, which
does the kubectl reads/writes and the printing.
"""

from dataclasses import dataclass, field

from backup.longhorn_reap_lib import logic
from lib.longhorn_lib.longhorn_backups import Backup


SEED_FLOOR_DEFAULT = 2


def completed_backup_records(backups: list[dict]) -> list[Backup]:
    """Every Completed Backup CR, labelled or not.

    A backup with no name or no `.status.volumeName` is dropped for the same reason
    `classify_backups` drops it: an empty volume name is never in `existing_volumes`, so it
    would read as stranded on an association that was never real. Restricting to Completed
    matters too — Longhorn's `retain` never prunes an Error backup, so those are the strays
    reaper's own path, not this selection's.
    """
    return [
        b
        for b in logic.longhorn_backups.from_items(backups)
        if b.name and b.volume and b.is_completed
    ]


def _row(backup: Backup) -> tuple[str, str, str, str]:
    """The (name, volume, created, job) row `logic.print_bucket` prints."""
    return backup.name, backup.volume, backup.created, backup.job


@dataclass
class HandMadeSelection:
    """What `select_hand_made` found. `refusal` set means delete nothing."""

    # (name, volume, created, job)
    superseded: list[tuple[str, str, str, str]] = field(default_factory=list)
    # (name, volume, reason)
    kept: list[tuple[str, str, str]] = field(default_factory=list)
    refusal: str | None = None


def select_hand_made(
    backups: list[dict],
    existing_volumes: set[str],
    *,
    claim: str = "",
    floor: int = SEED_FLOOR_DEFAULT,
) -> HandMadeSelection:
    """The unlabelled backups older than every backup their volume's rotation holds.

    THE FLOOR. A backup goes only once its volume holds at least `floor` Completed backups that
    DO carry a RecurringJob label — the state `retain` keeps on its own — AND it is strictly
    older than the oldest of them, so the rotation's chain already covers a later point in time.
    One made after the rotation started may be a deliberate extra recovery point, and is kept
    with its reason. One shard run is not coverage, so a volume below the floor keeps its backup
    and the reason is reported rather than silent. Ages compare as parsed instants, and a stamp
    that does not parse is never read as old, so its backup is kept.

    An empty `existing_volumes` is refused: it reads as "no volume is live", which would make
    every unlabelled backup look like a deleted volume's. `claim` narrows the selection to one
    PVC, which is how the Class C spend is paced when the whole set does not fit in a day.

    A `claim` no backup carries is refused too, rather than narrowing to nothing. A mistyped PVC
    name — or a volume name passed where a claim name belongs — would otherwise print "0
    superseded hand-made backup(s)" and exit 0, which reads as "this volume's are already gone".
    That is the shape of logic.py's founding incident, where a disarmed floor reported
    `0 reapable` and the operator read it as nothing to do.
    """
    records = completed_backup_records(backups)
    result = HandMadeSelection()
    if not existing_volumes:
        result.refusal = (
            "ABORT: the live-volume list is empty. An empty list is a broken read, not an empty "
            "cluster, and every unlabelled backup would misread as a deleted volume's. Nothing "
            "has been deleted."
        )
        return result
    if claim and not any(b.claim == claim for b in records):
        result.refusal = (
            "ABORT: no Completed backup records the PVC %s, so narrowing to it selects nothing "
            "and an empty plan would read as 'already retired'. Check the claim name — the mode "
            "matches the PVC Longhorn recorded on each backup, not a volume name."
            % claim
        )
        return result

    rotation_count: dict[str, int] = {}
    oldest_labelled: dict[str, float] = {}
    for b in records:
        if not b.job:
            continue
        rotation_count[b.volume] = rotation_count.get(b.volume, 0) + 1
        epoch = logic.parse_rfc3339_epoch(b.created)
        if epoch is not None:
            oldest_labelled[b.volume] = min(epoch, oldest_labelled.get(b.volume, epoch))

    candidates = [b for b in records if not b.job and (not claim or b.claim == claim)]
    for b in logic.newest_first(candidates):
        name, vol = b.name, b.volume
        if vol not in existing_volumes:
            result.kept.append(
                (
                    name,
                    vol,
                    "volume no longer exists — --apply-deleted-volumes takes it",
                )
            )
            continue
        held = rotation_count.get(vol, 0)
        if held < floor:
            result.kept.append(
                (
                    name,
                    vol,
                    "rotation holds %d labelled backup(s), below the floor of %d"
                    % (held, floor),
                )
            )
            continue
        reason = _not_older_than_rotation(b, oldest_labelled.get(vol))
        if reason:
            result.kept.append((name, vol, reason))
            continue
        result.superseded.append(_row(b))
    return result


def _not_older_than_rotation(backup: Backup, oldest: float | None) -> str:
    """Why `backup` is not older than its volume's oldest labelled backup, or ""."""
    created = logic.parse_rfc3339_epoch(backup.created)
    if created is None:
        return "creation time %r does not parse" % backup.created
    if oldest is None:
        return "no labelled backup on the volume has a creation time that parses"
    if created >= oldest:
        return "not older than the rotation's oldest labelled backup"
    return ""
