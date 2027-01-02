"""The `b2-longhorn` subcommand: whether Longhorn's B2 backups hold data, not just metadata.

It decrypts the B2 credentials, reads the bucket from inventory and each volume's backup target
from the cluster, lists the backup store through `lib.b2` and prints a per-volume table.
"""

import argparse
import subprocess
from collections.abc import Callable, Iterable, Mapping

from diagnostics.probe_lib.cli_parser import Subcommand
from diagnostics.probe_lib import core

from lib import observability
from lib.b2 import AUTHORIZE_URL as B2_AUTHORIZE_URL
from lib.b2 import B2Error, B2Session, Transport, file_length, http_json
from lib.json_types import as_object, as_object_list
from lib.k8s_objects import K8sObject
from lib.kubectl import DEFAULT_CLUSTER, kubectl
from lib.longhorn_lib import longhorn_backups

LONGHORN_PREFIX = "longhorn"

VOLUMES_ARGS = ("-n", "longhorn-system", "get", "volumes.longhorn.io", "-o", "json")

type KubectlRun = Callable[..., subprocess.CompletedProcess[str]]


def volume_backup_targets(_run: KubectlRun | None = None) -> dict[str, str]:
    """{longhorn volume: spec.backupTargetName}, so a report can tell B2 rows from R2 ones.

    A volume with no target set is returned as "" rather than omitted: absent from the map and
    present-but-blank are different states, and a caller that has to decide which store a
    backup went to needs to tell them apart.

    Raises:
        observability.Unreadable: kubectl failed, or answered something other than JSON.
    """
    run = _run or (lambda *args: kubectl(DEFAULT_CLUSTER, *args))
    command = f"kubectl {' '.join(VOLUMES_ARGS)}"
    out = run(*VOLUMES_ARGS)
    if out.returncode != 0:
        raise observability.Unreadable(f"{command} failed: {out.stderr.strip()}")
    doc = as_object(observability.parse_json(command, out.stdout), command)
    items = as_object_list(doc.get("items"), f"{command} items")
    volumes = [K8sObject.from_item(item) for item in items]
    return {v.name: v.spec.get("backupTargetName") or "" for v in volumes if v.name}


# DECIDED: b2_list_file_names is never a billable-bytes source; it sums current objects and
# under-reports what the cap measures. docs/monitoring/observability/observability-dashboards.md has the trap.
def list_store(
    key_id: str,
    app_key: str,
    bucket: str,
    prefix: str = LONGHORN_PREFIX,
    _transport: Transport = http_json,
) -> list[tuple[str, int]]:
    """The path, relative to `prefix`, and the byte size of each object under it.

    A B2 error on any call exits with B2's message rather than returning what was listed so
    far: a listing cut short by `transaction_cap_exceeded` would otherwise read as a store
    holding fewer blocks than it does. An object listed with no length exits the same way.
    """
    strip = prefix.rstrip("/") + "/"
    try:
        session = B2Session(
            key_id, app_key, timeout=observability.DEFAULT_TIMEOUT, transport=_transport
        )
        if not session.bucket_id:
            session.lookup_bucket(bucket)
        return [
            (entry.get("fileName", "").removeprefix(strip), file_length(entry))
            for entry in session.list_files(strip)
        ]
    except B2Error as exc:
        raise observability.Unreadable(f"B2 request failed: {exc}") from None


def count_per_volume(objects: Iterable[tuple[str, int]]) -> dict[str, dict[str, int]]:
    """Aggregate `list_store`'s objects per Longhorn volume.

    Longhorn lays a backup out as
    `backupstore/volumes/<aa>/<bb>/<volume>/{volume.cfg,backups/*.cfg,blocks/**/*.blk}`.
    The `.blk` files are the actual DATA; the `.cfg` files are only metadata, and that
    distinction is the entire point of this tool — a backup can be registered and report
    `Completed` in Longhorn while what actually landed in B2 is metadata describing blocks
    that are not there. Counting blocks is what makes "the data really is in B2" checkable.
    """
    vols = {}
    for path, size in objects:
        parts = path.split("/")
        if "volumes" not in parts:
            continue
        i = parts.index("volumes")
        if len(parts) < i + 4:  # volumes/<aa>/<bb>/<volume>/...
            continue
        v = vols.setdefault(parts[i + 3], {"blocks": 0, "block_bytes": 0, "cfgs": 0})
        if path.endswith(".blk"):
            v["blocks"] += 1
            v["block_bytes"] += size
        elif path.endswith(".cfg"):
            v["cfgs"] += 1
    return vols


def format_longhorn_summary(
    vols: Mapping[str, Mapping[str, int]],
    targets: Mapping[str, str],
) -> tuple[str, int]:
    """Render the per-volume table; non-zero exit if any volume has metadata but no data.

    `targets` maps volume name to its live `spec.backupTargetName`. A volume whose target is
    named and is not B2 backs up elsewhere, so its B2 metadata without blocks is left over
    from before the move, not a failed backup. A missing or blank target still fails.
    """
    if not vols:
        return "no Longhorn backup objects found under the prefix", 1
    width = max(len(n) for n in vols)
    rows, bad, off_b2 = [], [], []
    for name in sorted(vols):
        v = vols[name]
        rows.append(
            "%-*s  %6d blocks  %8.1f MB  %3d cfg"
            % (width, name, v["blocks"], v["block_bytes"] / 1e6, v["cfgs"])
        )
        if v["blocks"] == 0:
            target = targets.get(name)
            if target and target != longhorn_backups.B2_TARGET:
                off_b2.append("%s (target %s)" % (name, target))
            else:
                bad.append(name)
    out = "\n".join(rows)
    if off_b2:
        out += "\n\nmetadata only, ignored because the volume backs up off B2: %s" % (
            ", ".join(off_b2)
        )
    if bad:
        out += "\n\nNO DATA BLOCKS for: %s — metadata only, not restorable" % ", ".join(
            bad
        )
    return out, (1 if bad else 0)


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

    objects = list_store(
        core.sops_extract("longhorn_b2_key_id"),
        core.sops_extract("longhorn_b2_application_key"),
        bucket,
        ns.prefix,
    )
    text, code = format_longhorn_summary(
        count_per_volume(objects),
        volume_backup_targets(),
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
