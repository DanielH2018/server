#!/usr/bin/env python3
"""Delete the hidden versions of pruned Longhorn objects in the B2 weekly bucket now.

WHY THIS EXISTS. A Longhorn prune writes a hide marker over each block it drops. B2 bills the
hidden version until the bucket's lifecycle rule (`daysFromHidingToDeleting: 7`) removes it,
so a large prune can hold the bucket past monitor-bridge's 80% free-tier line for a week. This
deletes those versions early.

WHAT IT GIVES UP. ADR-0041 keeps every Longhorn block under a 7-day governance retention so
that a mistaken or hostile prune stays recoverable for that week: deleting the hide marker
brings the locked version back. This script removes that recovery path for every name it
purges, so it needs a key holding `bypassGovernance`, which only the operator's master key
does. The Longhorn key must never hold it (ADR-0041).

WHAT IT TOUCHES. Only names under `longhorn/backupstore/volumes/` whose current version is a
hide marker. A name whose current version is an upload is live and never touched, whatever
older versions it carries. Each purged name loses its upload versions first and its hide
marker last, so a run cut short leaves a name hidden, never resurrected. When B2 refuses one
delete, the run leaves the rest of that name's versions in place and goes on to the next name.
The refused name stays hidden, the run exits 1, and a second run retries it.

WHAT IT REPORTS. monitor-bridge's `b2_storage` row sums every version in the bucket, so the
count line splits that same total into current bytes, the purgeable hidden bytes, superseded
versions under live names, and bytes outside the Longhorn prefix. Only the second shrinks.
Neither total holds the bytes of unfinished large uploads, which B2 bills and lists at length 0.

WHAT IT COSTS. One authorize, one bucket lookup and one `b2_list_file_versions` page per 1,000
versions, all Class C. Each delete is Class A, which B2 does not meter.

Nothing is deleted without --apply. Credentials come from the environment, never argv.

Usage, from the primary checkout, which holds the inventory naming the bucket:
    B2_KEY_ID=... B2_APP_KEY=... uv run python scripts/backup/purge_hidden_versions.py [--apply]

EXIT CODES. 0 when the purge finished or the dry run listed it, 1 when the key lacks
`bypassGovernance` or B2 refused a delete, 64 when the credentials are missing, 75 when
B2 or the inventory could not be read, a version listed with no length included.
"""

import os
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

from diagnostics.probe_lib import core
from lib import observability
from lib.b2 import B2Error, B2Session, file_length
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK, TEMP_FAIL, USAGE_ERROR

BACKUPSTORE_PREFIX = "longhorn/backupstore/volumes/"
CAPABILITY = "bypassGovernance"
MAX_PAGES = 200
# B2's error code for a version that the lifecycle rule removed after the listing.
FILE_NOT_PRESENT = "file_not_present"
TAG = "b2-purge-hidden"


@dataclass(frozen=True)
class Version:
    """One entry of `b2_list_file_versions`: an upload, a hide marker or an unfinished upload."""

    name: str
    file_id: str
    action: str
    size: int

    @classmethod
    def parse(cls, entry: dict) -> "Version":
        return cls(
            entry["fileName"],
            entry["fileId"],
            entry.get("action", ""),
            file_length(entry),
        )


@dataclass(frozen=True)
class Census:
    """The bucket's listed versions, split by what a purge does to them."""

    current: int
    outside: int
    superseded: int
    hidden: dict[str, list[Version]]

    @property
    def hidden_bytes(self) -> int:
        return sum(v.size for vs in self.hidden.values() for v in vs)

    def total(self) -> int:
        return self.current + self.outside + self.superseded + self.hidden_bytes


def volume_of(key: str) -> str | None:
    """The volume a `<prefix><xx>/<yy>/<volume>/...` key belongs to, or None for a stray."""
    parts = key.removeprefix(BACKUPSTORE_PREFIX).split("/")
    return parts[2] if len(parts) >= 4 else None


def census(versions: list[Version]) -> Census:
    """Split a whole-bucket listing, given newest first per name, as B2 returns it."""
    current = outside = superseded = 0
    head: dict[str, Version] = {}
    hidden: dict[str, list[Version]] = defaultdict(list)
    for v in versions:
        first = head.setdefault(v.name, v)
        if not v.name.startswith(BACKUPSTORE_PREFIX):
            outside += v.size
        elif first.action == "hide":
            hidden[v.name].append(v)
        elif v is first:
            current += v.size
        else:
            superseded += v.size
    return Census(current, outside, superseded, dict(hidden))


def summary(bucket: str, c: Census) -> list[str]:
    """A count line, then the purgeable bytes per volume, largest first."""
    by_volume: dict[str, int] = defaultdict(int)
    for name, vs in c.hidden.items():
        by_volume[volume_of(name) or "(outside a volume)"] += sum(v.size for v in vs)
    lines = [
        f"{TAG}: {bucket} lists {c.total() / 1e9:.2f} GB: "
        f"{c.hidden_bytes / 1e9:.2f} GB in {len(c.hidden)} hidden names (purgeable), "
        f"{c.current / 1e9:.2f} GB current, {c.superseded / 1e9:.2f} GB superseded, "
        f"{c.outside / 1e9:.2f} GB outside {BACKUPSTORE_PREFIX}"
    ]
    for volume, size in sorted(by_volume.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {volume}  {size / 1e6:.1f} MB")
    return lines


@dataclass
class Purge:
    """What one purge did.

    Attributes:
        deleted: How many versions it deleted.
        gone: How many the lifecycle rule had removed after the listing.
        failures: One `name: error` line per refused name.
        unanswered: The error of the call B2 never answered, which ended the run, or None.
    """

    deleted: int = 0
    gone: int = 0
    failures: list[str] = field(default_factory=list)
    unanswered: str | None = None


def purge(session: B2Session, hidden: dict[str, list[Version]]) -> Purge:
    """Delete every version of each name in `hidden`, bypassing its governance retention.

    A name's uploads go before its hide markers, and its first refused delete ends that name,
    so no refusal makes a pruned object current again. A call B2 never answers ends the run.
    """
    done = Purge()
    for name, versions in hidden.items():
        for v in sorted(versions, key=lambda v: v.action == "hide"):
            try:
                session.delete(name, v.file_id, bypass_governance=True)
            except B2Error as exc:
                if exc.code is None:
                    done.unanswered = f"{name}: {exc}"
                    return done
                if exc.code != FILE_NOT_PRESENT:
                    done.failures.append(f"{name}: {exc}")
                    break
                done.gone += 1
            else:
                done.deleted += 1
    return done


def run(session: B2Session, bucket: str, apply: bool) -> tuple[int, list[str]]:
    """List, and with `apply` purge, over an authorized session. Returns (code, lines)."""
    if CAPABILITY not in session.capabilities:
        return FAILED, [
            f"{TAG}: refused: the key lacks {CAPABILITY}; "
            "only the operator's master key holds it"
        ]
    listing = session.list_files("", versions=True, max_pages=MAX_PAGES)
    c = census([Version.parse(e) for e in listing])
    lines = summary(bucket, c)
    if not apply:
        return OK, [*lines, f"{TAG}: dry run, nothing deleted; --apply to delete"]
    done = purge(session, c.hidden)
    line = (
        f"{TAG}: deleted {done.deleted} versions, {done.gone} already gone, "
        f"{session.class_c} Class C"
    )
    if done.failures:
        line += (
            f"; FAILED {len(done.failures)}, each name stays hidden and a second run "
            f"retries it: {done.failures[0]}"
        )
    if done.unanswered:
        line += f"; STOPPED, a second run deletes the rest: {done.unanswered}"
        return TEMP_FAIL, [*lines, line]
    if done.failures:
        return FAILED, [*lines, line]
    return OK, [*lines, line]


def main(
    argv: list[str] | None = None,
    *,
    _env: dict[str, str] | None = None,
    _session: Callable[[str, str], B2Session] = B2Session,
    _bucket: Callable[[], str] = core.longhorn_b2_bucket,
) -> int:
    """Run one listing, and with --apply one purge."""
    parser = ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument(
        "--apply", action="store_true", help="delete; without it, only list"
    )
    args = parser.parse_args(argv)
    env = os.environ if _env is None else _env
    key_id, app_key = env.get("B2_KEY_ID"), env.get("B2_APP_KEY")
    if not key_id or not app_key:
        print(f"{TAG}: error: set B2_KEY_ID and B2_APP_KEY", file=sys.stderr)
        return USAGE_ERROR
    try:
        bucket = _bucket()
        session = _session(key_id, app_key)
        session.lookup_bucket(bucket)
        code, lines = run(session, bucket, args.apply)
    except (B2Error, observability.Unreadable) as exc:
        print(f"{TAG}: error: {exc}", file=sys.stderr)
        return TEMP_FAIL
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
