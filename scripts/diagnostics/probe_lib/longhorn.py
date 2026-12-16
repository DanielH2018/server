"""Longhorn's B2 backup objects: what the estate holds and what it costs.

Backs the `b2-longhorn` and `b2-budget` subcommands. B2 publishes no usage API, so most of
this is reconstruction — from a listing of the backup store and from live Volume CRs. See
b2_ledger for the transaction ledger these commands record into.

Split again at 630 lines into three helper modules this one drives:

  - `b2_api.py`          — the paged listing (through `lib.b2`) and its parser
  - `longhorn_budget.py` — the Class C price of a retention prune, per weekly shard
  - `longhorn_cluster.py`— the live Volume/Backup/PV/BackupTarget reads

What stays here is the part that needs several of them at once: the two `run_*` subcommand
entry points, which decrypt the B2 credentials, read the bucket from inventory, record the
spend into `b2_ledger`, and print.
b2_ledger imports this module back by module object, so no helper module may import it.
"""

import argparse

from diagnostics.probe_lib.cli_parser import Subcommand
from diagnostics.probe_lib import b2_ledger as ledger
from diagnostics.probe_lib import core
from diagnostics.probe_lib.b2_api import (
    LONGHORN_PREFIX,
    b2_longhorn_lines,
    format_longhorn_summary,
    parse_longhorn_listing,
)
from diagnostics.probe_lib.longhorn_budget import (
    format_backup_budget,
    parse_backup_budget,
)
from diagnostics.probe_lib.longhorn_cluster import (
    pvc_names,
    volume_backup_targets,
    volume_owned_backup_counts,
    volume_shard_labels,
)

from lib.b2 import AUTHORIZE_URL as B2_AUTHORIZE_URL
from lib.kubectl import DEFAULT_CLUSTER


def run_b2_budget(ns: argparse.Namespace) -> int:
    """Project each weekly shard's Class C spend against B2's free-tier daily cap.

    One listing (~10 Class C), so it is cheap enough to run weekly and far too expensive to
    put in the 10-minute monitor cron.
    """
    if ns.dry_run:
        print(
            f"GET {B2_AUTHORIZE_URL} then b2_list_file_names prefix={ns.prefix.rstrip('/')}/ "
            "plus kubectl get volumes.longhorn.io,pv"
        )
        return 0

    stats: dict[str, int] = {}
    lines = b2_longhorn_lines(
        core.sops_extract("longhorn_b2_key_id"),
        core.sops_extract("longhorn_b2_application_key"),
        ns.bucket or core.longhorn_b2_bucket(),
        ns.prefix,
        _stats=stats,
    )
    ledger.record_b2_spend(
        "b2-budget",
        class_c=stats.get("class_c", 0),
        note=f"{stats.get('pages', 0)} pages",
    )
    vols = parse_backup_budget(lines)
    # Persist the per-volume prune price: `b2-deletions` prices deletions after the fact and cannot
    # re-measure the tree, and this listing costs 2-3 Class C.
    ledger.write_prune_snapshot(vols)
    cluster = getattr(ns, "cluster", DEFAULT_CLUSTER)
    text, code = format_backup_budget(
        vols,
        volume_shard_labels(cluster),
        pvc_names(cluster),
        volume_owned_backup_counts(cluster),
        volume_backup_targets(cluster),
    )
    print(text)
    return code


def run_b2_longhorn(ns: argparse.Namespace) -> int:
    """Prove Longhorn's backups hold real data blocks in B2, not just metadata.

    The design doc's §6 gate is that a service's data must be visible in its NEW backup
    path before the Docker copy is decommissioned, so slice 2 needs this per service.

    Costs a handful of transactions (one listing, paged at 1000 objects) — negligible
    against the daily free allowance, but not free: don't put it in a loop.
    """
    # Before the credential read: --dry-run describes the call without decrypting anything.
    if ns.dry_run:
        bucket = ns.bucket or core.longhorn_b2_bucket()
        print(
            f"GET {B2_AUTHORIZE_URL} then b2_list_file_names "
            f"bucket={bucket} prefix={ns.prefix.rstrip('/')}/ "
            "plus kubectl get volumes.longhorn.io"
        )
        return 0

    bucket = ns.bucket or core.longhorn_b2_bucket()
    stats: dict[str, int] = {}
    lines = b2_longhorn_lines(
        core.sops_extract("longhorn_b2_key_id"),
        core.sops_extract("longhorn_b2_application_key"),
        bucket,
        ns.prefix,
        _stats=stats,
    )
    ledger.record_b2_spend(
        "b2-longhorn",
        class_c=stats.get("class_c", 0),
        note=f"{stats.get('pages', 0)} pages",
    )
    text, code = format_longhorn_summary(
        parse_longhorn_listing(lines),
        volume_backup_targets(getattr(ns, "cluster", DEFAULT_CLUSTER)),
    )
    print(text)
    return code


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--bucket", help="override the bucket inventory's k3s_longhorn_b2_bucket names"
    )
    parser.add_argument(
        "--prefix", default=LONGHORN_PREFIX, help="B2 prefix Longhorn writes under"
    )


B2_LONGHORN = Subcommand(
    name="b2-longhorn",
    summary="Longhorn backup objects in B2, per volume — proves DATA blocks landed, not just "
    "metadata (exit 1 if any volume has none)",
    help="Longhorn backup objects in B2, per volume — proves DATA blocks landed, "
    "not just metadata",
    arguments=_arguments,
    run=run_b2_longhorn,
    exits=("every volume has data blocks", "a volume has none"),
)
B2_BUDGET = Subcommand(
    name="b2-budget",
    summary="per-shard Class C projection against B2's free-tier daily cap (exit 1 if a "
    "weekly shard is over budget)",
    help="per-shard Class C projection against B2's free-tier daily cap",
    arguments=_arguments,
    run=run_b2_budget,
    exits=("every weekly shard is within budget", "a weekly shard is over budget"),
)
