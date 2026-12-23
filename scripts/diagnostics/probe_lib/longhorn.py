"""The `b2-longhorn` subcommand: whether Longhorn's B2 backups hold data, not just metadata.

`b2_api.py` lists the backup store through `lib.b2` and formats the per-volume table. This
module decrypts the B2 credentials, reads the bucket from inventory and each volume's backup
target from the cluster, and prints the table.
"""

import argparse
import subprocess
from collections.abc import Callable

from diagnostics.probe_lib.cli_parser import Subcommand
from diagnostics.probe_lib import core
from diagnostics.probe_lib.b2_api import (
    LONGHORN_PREFIX,
    b2_longhorn_lines,
    format_longhorn_summary,
    parse_longhorn_listing,
)

from lib import observability
from lib.b2 import AUTHORIZE_URL as B2_AUTHORIZE_URL
from lib.json_types import as_object, as_object_list
from lib.k8s_objects import K8sObject
from lib.kubectl import DEFAULT_CLUSTER, kubectl

VOLUMES_ARGS = ("-n", "longhorn-system", "get", "volumes.longhorn.io", "-o", "json")

type KubectlRun = Callable[..., subprocess.CompletedProcess[str]]


def volume_backup_targets(
    cluster: str = DEFAULT_CLUSTER, _run: KubectlRun | None = None
) -> dict[str, str]:
    """{longhorn volume: spec.backupTargetName}, so a report can tell B2 rows from R2 ones.

    A volume with no target set is returned as "" rather than omitted: absent from the map and
    present-but-blank are different states, and a caller that has to decide which store a
    backup went to needs to tell them apart.

    Raises:
        observability.Unreadable: kubectl failed, or answered something other than JSON.
    """
    run = _run or (lambda *args: kubectl(cluster, *args))
    command = f"kubectl {' '.join(VOLUMES_ARGS)}"
    out = run(*VOLUMES_ARGS)
    if out.returncode != 0:
        raise observability.Unreadable(f"{command} failed: {out.stderr.strip()}")
    doc = as_object(observability.parse_json(command, out.stdout), command)
    items = as_object_list(doc.get("items"), f"{command} items")
    volumes = [K8sObject.from_item(item) for item in items]
    return {v.name: v.spec.get("backupTargetName") or "" for v in volumes if v.name}


def run_b2_longhorn(ns: argparse.Namespace) -> int:
    """Prove Longhorn's backups hold real data blocks in B2, not just metadata.

    The design doc's §6 gate is that a service's data must be visible in its NEW backup
    path before the Docker copy is decommissioned, so slice 2 needs this per service.

    Costs a handful of transactions (one listing, paged at 1000 objects) — negligible
    against the daily free allowance, but not free: don't put it in a loop.
    """
    bucket = ns.bucket or core.longhorn_b2_bucket()
    # Before the credential read: --dry-run describes the call without decrypting anything.
    if ns.dry_run:
        print(
            f"GET {B2_AUTHORIZE_URL} then b2_list_file_names "
            f"bucket={bucket} prefix={ns.prefix.rstrip('/')}/ "
            "plus kubectl get volumes.longhorn.io"
        )
        return 0

    lines = b2_longhorn_lines(
        core.sops_extract("longhorn_b2_key_id"),
        core.sops_extract("longhorn_b2_application_key"),
        bucket,
        ns.prefix,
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
