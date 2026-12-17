"""The B2 spend ledger: what maintenance tools spent, since B2 publishes no usage API.

Backs the `b2-spend` and `b2-deletions` subcommands. B2 charges per transaction class and
reports the totals nowhere an API can reach: the Native API has no usage operation, and the
per-class Usage Reports are Partner-tier. Backup spend is recoverable from Longhorn's logs
(see BACKUP_BLOCKS_RE), but MAINTENANCE spend — the drains, inventories and verification
listings an operator runs by hand — leaves no trace at all once the terminal scrolls.
Anything that talks to B2 records what it spent here, so the controllable half of the bill
stops being guesswork.

Patched in tests via the module attribute (`ledger.B2_LEDGER_DIR`), so keep callers inside
this module referring to the bare name and let the tests patch here. See core's
docstring for why that matters.

What stays here is the ledger store plus the two `run_*` entry points. The `b2-spend` report
itself — the log parse, the per-target split and the rendering — moved to `b2_spend.py` when
this file reached its 600-line cap.
"""

import argparse
import json
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import TypedDict

from diagnostics.probe_lib.cli_parser import Subcommand
from diagnostics.probe_lib import core
from lib import observability
from diagnostics.probe_lib import longhorn, longhorn_cluster
from diagnostics.probe_lib.b2_spend import (
    SPEND_LOGQL,
    format_backup_spend,
    parse_backup_spend,
)
from lib.json_types import as_object
from lib.kubectl import DEFAULT_CLUSTER

from diagnostics.probe_lib.core import _CHICAGO, _rows_from_loki, parse_duration_seconds
from lib.observability import loki_endpoint
from lib.obs_api import loki_query_url

B2_LEDGER_DIR = os.path.expanduser("~/.local/state/homelab/b2-ledger")


class NamedDeletion(TypedDict):
    backup: str
    volume: str


class ChargedDeletion(NamedDeletion):
    class_c: int


class Deletion(NamedDeletion):
    stamp: int


class PricedDeletion(Deletion, ChargedDeletion):
    pass


def b2_ledger_path(day: str | None = None) -> str:
    """One TSV per UTC day — the day B2's own counters reset on, not the local day."""
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return os.path.join(B2_LEDGER_DIR, f"{day}.tsv")


def record_b2_spend(
    tool: str,
    class_a: int = 0,
    class_b: int = 0,
    class_c: int = 0,
    note: str = "",
    _now: datetime | None = None,
    day: str | None = None,
) -> None:
    """Append one line of spend. Never raises: a ledger failure must not fail the real work.

    `day` charges the spend to a UTC day other than today's. A tool that reports its own spend
    as it happens never needs it; one that accounts for spend AFTER the fact does, because B2's
    caps reset per UTC day — a deletion at 23:50 UTC discovered by the next morning's run
    belongs to the cap it actually consumed, not to the cap the run happens to fall under.
    """
    try:
        os.makedirs(B2_LEDGER_DIR, exist_ok=True)
        stamp = (_now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = "\t".join(
            [
                stamp,
                tool,
                str(class_a),
                str(class_b),
                str(class_c),
                note.replace("\t", " "),
            ]
        )
        with open(b2_ledger_path(day), "a") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def parse_b2_ledger(lines: Iterable[str]) -> dict[str, dict[str, int]]:
    """TSV lines -> per-tool {class_a, class_b, class_c, runs}. Malformed lines are skipped."""
    tools: dict[str, dict[str, int]] = {}
    for line in lines:
        parts = line.rstrip("\n").split("\t")
        if len(parts) < 5:
            continue
        try:
            a, b, c = int(parts[2]), int(parts[3]), int(parts[4])
        except ValueError:
            continue
        entry = tools.setdefault(
            parts[1], {"runs": 0, "class_a": 0, "class_b": 0, "class_c": 0}
        )
        entry["runs"] += 1
        entry["class_a"] += a
        entry["class_b"] += b
        entry["class_c"] += c
    return tools


def read_b2_ledger(day: str | None = None) -> dict[str, dict[str, int]]:
    try:
        with open(b2_ledger_path(day)) as fh:
            return parse_b2_ledger(fh.readlines())
    except OSError:
        return {}


# --- b2-spend: measured backup spend ----------------------------------------------------------


def run_b2_spend(ns: argparse.Namespace) -> int:
    """Measured Class B spend from Longhorn's own logs, over --since.

    Costs nothing against B2 — it reads Loki, not the backup store. This is the counterpart to
    b2-budget: that one PROJECTS Class C from block counts, this one MEASURES Class B from what
    the backups actually did.
    """
    seconds = parse_duration_seconds(ns.since)
    end_s = datetime.now(_CHICAGO).timestamp()
    base, pin = loki_endpoint()
    url = loki_query_url(
        base,
        SPEND_LOGQL,
        ns.limit,
        start=int((end_s - seconds) * 1e9),
        end=int(end_s * 1e9),
        direction="forward",
    )
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)
    rows = _rows_from_loki(
        as_object(observability.CLIENT.parsed(url, resolve=pin), "Loki response")
    )
    cluster = getattr(ns, "cluster", DEFAULT_CLUSTER)
    # Reads Loki, not B2 — nothing to record for this command itself.
    print(
        format_backup_spend(
            parse_backup_spend(rows),
            ns.since,
            longhorn.pvc_names(cluster),
            read_b2_ledger(),
            longhorn.volume_backup_targets(cluster),
        )
    )
    return 0


# --- b2-deletions: charge a deletion that already happened -------------------------------------

# Anchor on Complete, never Start: counting both doubles every deletion, and Complete is the line
# that spent the transactions.
DELETE_COMPLETE_RE = re.compile(
    r"Complete deleting backup (?P<target>s3://[^\s?\"]+)\?"
    r"backup=(?P<backup>[A-Za-z0-9_-]+)&volume=(?P<volume>pvc-[0-9a-f-]{36})"
)
DELETIONS_LOGQL = '{namespace="longhorn-system"} |= "Complete deleting backup"'
PRUNE_SNAPSHOT_NAME = "prune-costs.json"


def prune_snapshot_path() -> str:
    return os.path.join(B2_LEDGER_DIR, PRUNE_SNAPSHOT_NAME)


def write_prune_snapshot(
    vols: Mapping[str, Mapping[str, object]], _now: datetime | None = None
) -> None:
    """Persist `{volume: prune}` plus when it was measured. Never raises, like record_b2_spend."""
    try:
        os.makedirs(B2_LEDGER_DIR, exist_ok=True)
        stamp = (_now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = {
            "measured_at": stamp,
            "volumes": {vol: v["prune"] for vol, v in vols.items() if "prune" in v},
        }
        with open(prune_snapshot_path(), "w") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
    except OSError:
        pass


def read_prune_snapshot() -> tuple[str, dict[str, int]]:
    """-> (measured_at, {volume: prune}). ({}, "") when nothing has written one yet."""
    try:
        with open(prune_snapshot_path()) as fh:
            payload = json.load(fh)
    except OSError, json.JSONDecodeError, ValueError:
        return "", {}
    volumes = payload.get("volumes")
    if not isinstance(volumes, dict):
        return "", {}
    return payload.get("measured_at", ""), volumes


def parse_backup_deletions(
    rows: Iterable[tuple[int, str]], target_url: str | None
) -> list[Deletion]:
    """[(ns_timestamp, line)] -> [{stamp, backup, volume}] for deletions against `target_url`.

    Filtering on the target is the whole reason this takes an argument. The cluster deletes
    against two backup stores and only one is B2; an R2 deletion charged here would inflate the
    ledger against a daily cap that does not govern R2 at all. An empty `target_url` means the
    caller could not establish which store is B2, so nothing is claimed.
    """
    if not target_url:
        return []
    seen: set[str] = set()
    out: list[Deletion] = []
    for ts, line in rows:
        m = DELETE_COMPLETE_RE.search(line)
        if not m or m.group("target") != target_url:
            continue
        backup = m.group("backup")
        # Loki can return a line twice across overlapping chunks; a backup ID is deleted once, so it
        # is a safe key.
        if backup in seen:
            continue
        seen.add(backup)
        out.append({"stamp": ts, "backup": backup, "volume": m.group("volume")})
    return out


LEDGER_DELETIONS_TOOL = "b2-deletions"
_LEDGER_BACKUP_ID_RE = re.compile(r"\b(backup-[A-Za-z0-9_-]+)\b")


def recorded_deletion_ids(days: Iterable[str]) -> set[str]:
    """Backup IDs this tool has already charged, read from the raw ledger lines of `days`.

    `read_b2_ledger` cannot answer this: it collapses to per-tool totals and drops the note the
    ID lives in. Reading several days matters because a deletion just before 00:00 UTC is
    recorded in one day's file and re-seen by the next run, whose file is a different one.
    """
    ids: set[str] = set()
    for day in days:
        try:
            with open(b2_ledger_path(day)) as fh:
                lines = fh.readlines()
        except OSError:
            continue
        for line in lines:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 6 or parts[1] != LEDGER_DELETIONS_TOOL:
                continue
            m = _LEDGER_BACKUP_ID_RE.search(parts[5])
            if m:
                ids.add(m.group(1))
    return ids


def deletion_utc_day(ns_timestamp: float) -> str:
    """The UTC day a Loki row's nanosecond timestamp falls on, as `YYYY-MM-DD`."""
    return datetime.fromtimestamp(ns_timestamp / 1e9, timezone.utc).strftime("%Y-%m-%d")


def ledger_days_spanning(seconds: float, _now: datetime | None = None) -> list[str]:
    """Every UTC ledger day a `--since <seconds>` window can have written into, newest first."""
    end = (_now or datetime.now(timezone.utc)).timestamp()
    days: list[str] = []
    t = end
    while t > end - seconds - 86400:
        day = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        if day not in days:
            days.append(day)
        t -= 86400
    return days


def price_deletions(
    deletions: Iterable[Deletion], prices: Mapping[str, int]
) -> tuple[list[PricedDeletion], list[Deletion]]:
    """-> (priced, unpriced). A deletion's Class C cost is its volume's whole-block-tree walk.

    `DeleteDeltaBlockBackup` runs `getBlockNamesForVolume`, one delimited ListObjects per
    `blocks/` directory, so the price is `1 + lv1 + lv2` — the figure `parse_backup_budget`
    already computes. A volume absent from the snapshot is returned UNPRICED rather than charged
    zero: a silent zero is indistinguishable from a free deletion, and understating is the
    failure mode this ledger exists to prevent.
    """
    priced: list[PricedDeletion] = []
    unpriced: list[Deletion] = []
    for d in deletions:
        cost = prices.get(d["volume"])
        if cost is None:
            unpriced.append(d)
        else:
            priced.append(
                PricedDeletion(
                    stamp=d["stamp"],
                    backup=d["backup"],
                    volume=d["volume"],
                    class_c=cost,
                )
            )
    return priced, unpriced


def deletions_summary_line(charged: int, skipped: int, unpriced: int) -> str:
    """The one line a completed `b2-deletions` run always prints, of a fixed shape.

    Check 10 of the Longhorn backup heartbeat reads it to decide whether this cron is still
    alive (`scripts/lib/longhorn_lib/longhorn_cron_evidence_logic.py`). The shape is the interface, so a
    reword here blinds that check and its tests match this text as written.
    """
    return "b2-deletions: charged %d, skipped %d, unpriced %d" % (
        charged,
        skipped,
        unpriced,
    )


def deletions_declined_line(reason: str) -> str:
    """The same slot, for a run that completed without classifying anything.

    A disarmed or absent BackupTarget is a legitimate no-op, not a dead cron, and it never
    reaches `format_backup_deletions`. Without its own recognised line it would read as silence
    and page every day.
    """
    return "b2-deletions: declined: %s" % reason


def format_declined_deletions() -> str:
    """What a run prints when it cannot tell the B2 store from the R2 one.

    Disarmed or absent: declining beats matching everything, because the R2 deletions in the
    same log stream would be charged to B2's cap. It ends with the same recognised slot a
    charging run ends with, so check 10 reads a legitimate no-op as a completed run rather
    than as a cron that has stopped.
    """
    return "\n".join(
        [
            "the B2 BackupTarget has no URL — disarmed, or the CR is gone. Nothing "
            "classified; pass --target-url to charge deletions against a store this cannot "
            "read.",
            deletions_declined_line("the B2 BackupTarget has no URL"),
        ]
    )


def format_backup_deletions(
    priced: Sequence[ChargedDeletion],
    unpriced: Sequence[NamedDeletion],
    skipped: int,
    window: str,
    measured_at: str,
    names: Mapping[str, str] | None = None,
) -> tuple[str, int]:
    """Render what was charged, what could not be, and how old the price is.

    Ends with `deletions_summary_line`, unconditionally, whatever the three counts are.

    Exit 1 when a deletion went unpriced. That is the one state an operator has to act on — the
    transactions were spent, the tree that would have priced them is gone, and no later run can
    recover the figure. Everything else here is a meter.
    """
    names = names or {}
    rows = []
    if priced:
        rows.append("%-24s %-26s %8s" % ("PVC", "BACKUP", "CLASS C"))
        for d in sorted(priced, key=lambda x: -x["class_c"]):
            rows.append(
                "%-24s %-26s %8d"
                % (names.get(d["volume"], d["volume"])[:24], d["backup"], d["class_c"])
            )
        rows.append("")
        rows.append(
            "charged %d deletion(s) over %s: %d Class C, priced from the %s block-tree listing"
            % (
                len(priced),
                window,
                sum(d["class_c"] for d in priced),
                measured_at or "(unknown date)",
            )
        )
        rows.append(
            "  That price is a MODEL, not a measurement: the tree each deletion walked is gone, "
            "and a listing taken after the deletion is smaller than the one it walked. The "
            "figure is therefore a floor. Run b2-budget before the prune window to keep it tight."
        )
    else:
        rows.append(f"no new B2 backup deletions in the last {window}")
    if skipped:
        rows.append(
            "%d deletion(s) already in the ledger from an earlier run — not re-charged"
            % skipped
        )
    if unpriced:
        rows.append("")
        rows.append(
            "UNPRICED — these deletions spent Class C that cannot now be recovered:"
        )
        for d in unpriced:
            rows.append(
                "  %-24s %s" % (names.get(d["volume"], d["volume"])[:24], d["backup"])
            )
        rows.append(
            "  Their volume is absent from the block-tree snapshot, so nothing prices them. "
            "Each is recorded at zero with UNPRICED in the note — the ledger says the deletion "
            "happened and that its cost is unrecoverable. Run `probe.py b2-budget` to write a "
            "snapshot; every later deletion of these volumes is then chargeable."
        )
    rows.append(deletions_summary_line(len(priced), skipped, len(unpriced)))
    return "\n".join(rows), (1 if unpriced else 0)


def run_b2_deletions(ns: argparse.Namespace) -> int:
    """Charge Longhorn's completed backup deletions to today's ledger, after the fact.

    `record_b2_spend` is called only from the two read-only listing commands, so the one class
    of operation it exists to capture — a deletion, which walks a whole block tree at ~1.28
    Class C per stored block — would otherwise write no line at all. Deriving it from
    `longhorn-manager`'s own logs needs no cooperation from whoever ran the deletion, which is
    the property a manual record call inside each drop playbook would still lack.

    Reads Loki and the Kubernetes API only. It spends nothing on B2, so it is safe on a timer.
    """
    seconds = parse_duration_seconds(ns.since)
    end_s = datetime.now(_CHICAGO).timestamp()
    base, pin = loki_endpoint()
    url = loki_query_url(
        base,
        DELETIONS_LOGQL,
        ns.limit,
        start=int((end_s - seconds) * 1e9),
        end=int(end_s * 1e9),
        direction="forward",
    )
    if ns.dry_run:
        return core.print_dry_run(url, resolve=pin)

    target = ns.target_url or longhorn_cluster.backup_target_url(
        cluster=getattr(ns, "cluster", DEFAULT_CLUSTER)
    )
    if not target:
        # Disarmed or absent: decline, since the R2 deletions in the same log stream would be
        # charged to B2's cap.
        print(format_declined_deletions())
        return 0

    rows = _rows_from_loki(
        as_object(observability.CLIENT.parsed(url, resolve=pin), "Loki response")
    )
    deletions = parse_backup_deletions(rows, target)
    # A deletion is charged to its UTC day, so read every ledger day the window spans or
    # pre-midnight deletions are re-charged.
    already = recorded_deletion_ids(ledger_days_spanning(seconds))
    fresh = [d for d in deletions if d["backup"] not in already]
    measured_at, prices = read_prune_snapshot()
    priced, unpriced = price_deletions(fresh, prices)

    if not ns.no_record:
        for d in priced:
            record_b2_spend(
                LEDGER_DELETIONS_TOOL,
                class_c=d["class_c"],
                note="%s vol=%s priced from %s listing"
                % (d["backup"], d["volume"], measured_at or "unknown"),
                day=deletion_utc_day(d["stamp"]),
            )
        # An unpriced deletion is recorded at zero with UNPRICED: the zero understates spend, but
        # omitting it leaves no trace, and a later snapshot would price it wrongly.
        for d in unpriced:
            record_b2_spend(
                LEDGER_DELETIONS_TOOL,
                class_c=0,
                note="%s vol=%s UNPRICED — no block-tree snapshot covered this volume"
                % (d["backup"], d["volume"]),
                day=deletion_utc_day(d["stamp"]),
            )
    text, code = format_backup_deletions(
        priced,
        unpriced,
        len(deletions) - len(fresh),
        ns.since,
        measured_at,
        longhorn.pvc_names(getattr(ns, "cluster", DEFAULT_CLUSTER)),
    )
    print(text)
    return code


def _spend_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default="24h", help="window, e.g. 30m/6h/2d/1w")
    parser.add_argument("--limit", type=int, default=1000)


def _deletions_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default="26h", help="window, e.g. 30m/6h/2d/1w")
    parser.add_argument("--limit", type=int, default=1000)
    parser.add_argument(
        "--target-url",
        dest="target_url",
        default="",
        help="B2 backupTargetURL to charge against, when the BackupTarget CR cannot be read "
        "(it is disarmed, or kubectl is unavailable)",
    )
    parser.add_argument(
        "--no-record",
        action="store_true",
        dest="no_record",
        help="report what would be charged without writing the ledger",
    )


B2_SPEND = Subcommand(
    name="b2-spend",
    summary="MEASURED Class B spend from Longhorn's own logs (Loki-only, spends nothing on B2)",
    help="MEASURED Class B spend from Longhorn's own logs (b2-budget projects Class C; "
    "this counts what backups actually cost). Reads Loki, spends nothing on B2.",
    arguments=_spend_arguments,
    run=run_b2_spend,
)
B2_DELETIONS = Subcommand(
    name="b2-deletions",
    summary="charge completed Longhorn backup deletions to the ledger, priced from the last "
    "b2-budget listing (exit 1 when one cannot be priced)",
    help="charge completed Longhorn backup deletions to today's ledger, priced from the "
    "block-tree counts the last b2-budget listing wrote. Reads Loki and the Kubernetes "
    "API; spends nothing on B2.",
    arguments=_deletions_arguments,
    run=run_b2_deletions,
    exits=("every deletion was priced", "a deletion could not be priced"),
)
