"""Run the stop conditions of `docs/recovery/k3s-etcd-restore.md` in order, exit code naming the first failure.

A `--cluster-reset` restore rolls the whole cluster back to the snapshot's moment, and two facts
decide whether the snapshot it rolls back to is a backup at all. Each is a verdict over the stamps the
crons write, the runner stops at the first failure, and the exit code is the gate number (the shape
`k3s_upgrade.py` sets). Run it BEFORE `systemctl stop k3s`.

The gates, in the order the runbook gives them:

  1. The off-box listing leg is proven. The weekly `--list-only` drill on daniel-box writes
     `/var/lib/etcd-restore-drill/last-success-list-only` when the R2 credentials, bucket and
     folder work and `k3s etcd-snapshot list` with explicit `--etcd-s3-*` flags returns real
     snapshots. The stamp must say
     `mode=list-only` and be younger than `MAX_DRILL_AGE_DAYS`, one weekly cadence plus a day.
  2. The cluster token has an off-box baseline. Since 2026-08-20 the snapshot's bootstrap
     blob — CA certs, service key, the Secrets encryption config — is encrypted with the
     cluster token, so a restore onto a rebuilt host restores nothing without the copy. The
     operator stamps `/var/lib/homelab/etcd-token.sha256` at the moment the copy is taken, and
     the daily off-box cron reports DOWN when the live token stops matching it. The stamp is
     root-only by design, so this gate checks that it EXISTS; the match is the cron's verdict
     and `CheckFailed` for `etcd-snapshot-offbox` is where to read it.
  3. The snapshot you named is one the cluster knows and calls restorable. k3s records every
     local and S3 snapshot as an `ETCDSnapshotFile`, whose `spec.snapshotName` is the
     snapshot's name and whose `status.readyToUse` says whether it can be restored at all. A name
     carrying `/` is refused before the cluster is asked, because the cluster records names and a
     path matches none of them.

Gates 1 and 2 read only daniel-box: both stop conditions are about what survives the host, not about
what runs on it, so they fail on any other host rather than reading an absent directory as a pass.
`ETCD_DRILL_STATE_DIR` and `HOMELAB_STATE_DIR` point them elsewhere. Gate 3 is the one cluster read,
through `lib.kubectl` naming `prod`, so a staging kubectl is refused here too — run it before
`systemctl stop k3s`, while the API server still answers.

A SINGLE GATE CAN BE RUN ON ITS OWN, and that is how gate 3 stops being exercised only on the
day of a real restore. Gate 3's live dependencies — the readonly SA's access to
`etcdsnapshotfiles`, and k3s still recording that CR at all — would otherwise first be read
during an outage, so the weekly `--list-only` etcd restore drill runs `--gate 3` against the
snapshot name it just listed and treats any refusal as a drill failure. That drill
cannot run the whole runner: gate 1 reads the stamp the same drill writes, which is circular,
and gate 2's stamp is the operator's to take.

Exit codes:
  0      every gate run passed
  1..3   the first gate that failed, by its number above
  64     usage
  69     the cluster could not be asked (no kubectl, no readable kubeconfig, wrong cluster,
         or a list that returned nothing parseable)

Usage:
    uv run python scripts/deploy_tools/runbook_gates.py etcd-restore <snapshot-name>
    uv run python scripts/deploy_tools/runbook_gates.py etcd-restore --gate 3 <snapshot-name>
"""

import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path as _Path
from typing import TextIO


from deploy_tools.runbook_gates_lib import gate_runner
from deploy_tools.runbook_gates_lib.gate_runner import (
    Gate,
    cluster_items,
    stamp_dir_missing,
)
from lib.k8s_objects import K8sObject
from lib.kubectl import DEFAULT_TOOLS, Tools

RUNBOOK = "docs/recovery/k3s-etcd-restore.md"

SNAPSHOT_FILES_ARGS = ("get", "etcdsnapshotfiles.k3s.cattle.io", "-o", "json")

DRILL_STATE_DIR = "/var/lib/etcd-restore-drill"
DRILL_STAMP = "last-success-list-only"
DRILL_MODE = "list-only"
# One weekly cadence plus a day, the deadline the drill unit's textfile verdict declares.
MAX_DRILL_AGE_DAYS = 8

HOMELAB_STATE_DIR = "/var/lib/homelab"
TOKEN_STAMP = "etcd-token.sha256"


def parse_drill_stamp(body: str) -> dict[str, str]:
    """The `key=value` lines of a drill stamp, as the drill script writes them."""
    fields = {}
    for line in body.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def unproven_listing(
    state_dir: str | os.PathLike,
    now: float | None = None,
    max_age_s: float = MAX_DRILL_AGE_DAYS * 86400,
) -> list[str]:
    """Why the list-only stamp does not prove the off-box listing, or nothing when it does.

    Absent, unreadable, the wrong mode, no epoch, or too old are each a failure with its own
    message, because each needs a different fix.
    """
    missing = stamp_dir_missing(
        state_dir, "daniel-box, the host that runs the weekly drill"
    )
    if missing:
        return missing
    stamp = _Path(state_dir) / DRILL_STAMP
    try:
        fields = parse_drill_stamp(stamp.read_text())
    except FileNotFoundError:
        return [
            f"<{stamp} does not exist — the weekly list-only drill on daniel-box has never passed here>"
        ]
    except OSError as exc:
        return [f"<cannot read {stamp}: {exc}>"]
    mode = fields.get("mode", "")
    if mode != DRILL_MODE:
        return [f"{stamp} records mode={mode or 'nothing'}, not {DRILL_MODE}"]
    try:
        epoch = float(fields["epoch"])
    except KeyError, ValueError:
        return [f"{stamp} carries no readable epoch"]
    age_s = (time.time() if now is None else now) - epoch
    if age_s > max_age_s:
        return [
            f"the list-only drill last passed {age_s / 86400:.1f} days ago "
            f"(window {max_age_s / 86400:.0f} days; snapshot {fields.get('snapshot', '?')})"
        ]
    return []


def missing_token_baseline(state_dir: str | os.PathLike) -> list[str]:
    """The reason no off-box token baseline is on record, or nothing when the stamp exists."""
    missing = stamp_dir_missing(state_dir, "daniel-box, where the stamp is taken")
    if missing:
        return missing
    stamp = _Path(state_dir) / TOKEN_STAMP
    if stamp.is_file():
        return []
    return [
        f"<{stamp} does not exist — copy /var/lib/rancher/k3s/server/token out of band, "
        "then take the stamp (the runbook has the command); every snapshot since 2026-08-20 "
        "is undecryptable without that copy>"
    ]


def unusable_snapshot_name(name: str) -> list[str]:
    """Why the cluster can hold no snapshot of this name. Asks nothing.

    An `ETCDSnapshotFile` records a bare name, so an empty name and a path match none, whatever
    the cluster holds.
    """
    if not name.strip():
        return ["<no snapshot name given — pass the one you intend to restore>"]
    if "/" in name:
        return [
            f"{name} is a path, and the cluster records snapshots by name — pass the "
            "bare name the runbook's *Listing what is available* printed, not a file:// or "
            "s3:// location"
        ]
    return []


@dataclass(frozen=True)
class EtcdSnapshotFile:
    """One `etcdsnapshotfiles.k3s.cattle.io` object.

    Attributes:
        name: `.spec.snapshotName`, what `--cluster-reset-restore-path` takes.
        location: `.spec.location`, a `file://` or `s3://` URL.
        ready: `.status.readyToUse`; None when k3s wrote no boolean. Only True clears a restore.
        error: `.status.error.message`, k3s's reason it is not ready, stripped.
    """

    name: str
    location: str
    ready: bool | None
    error: str

    @classmethod
    def from_item(cls, item: Mapping) -> EtcdSnapshotFile:
        """One entry of `kubectl get etcdsnapshotfiles.k3s.cattle.io -o json`'s `.items`."""
        obj = K8sObject.from_item(item)
        error = obj.status.get("error") or {}
        ready = obj.status.get("readyToUse")
        return cls(
            name=str(obj.spec.get("snapshotName") or ""),
            location=str(obj.spec.get("location") or ""),
            ready=ready if isinstance(ready, bool) else None,
            error=str(error.get("message") or "").strip(),
        )

    def state(self) -> str:
        """Where this copy is and whether k3s calls it usable, on one line."""
        reason = f": {self.error}" if self.error else ""
        return f"{self.name} reports readyToUse={self.ready} (location {self.location or '?'}){reason}"


def snapshot_not_restorable(
    name: str, snapshots: Sequence[EtcdSnapshotFile]
) -> list[str]:
    """Why no `ETCDSnapshotFile` of the cluster clears a restore of `name`.

    k3s records a snapshot once for the local disk and once for the bucket, so one usable copy
    is enough. Unknown and not-`readyToUse` are separate offenders. An unknown name lists what the
    cluster DOES record, because the two ways to get here need different fixes: a typo, or a
    bucket whose snapshots k3s has not reconciled into CRs.
    """
    copies = [snapshot for snapshot in snapshots if snapshot.name == name]
    if not copies:
        known = {snapshot.name for snapshot in snapshots if snapshot.name}
        recorded = ", ".join(sorted(known)) if known else "no snapshots at all"
        return [
            f"no ETCDSnapshotFile records {name} — the cluster records {recorded}. "
            "A snapshot k3s has not reconciled into a CR has no verdict here; "
            "the runbook's *Listing what is available*, run as root, reads the bucket itself: "
            "`k3s etcd-snapshot list` while k3s runs, a SigV4 ListObjectsV2 once it is stopped"
        ]
    if any(copy.ready is True for copy in copies):
        return []
    return [copy.state() for copy in copies]


def _gate_listing(
    drill_dir: str, _homelab_dir: str, now: float, _snapshot: str, _tools: Tools
) -> list[str]:
    return unproven_listing(drill_dir, now)


def _gate_token(
    _drill_dir: str, homelab_dir: str, _now: float, _snapshot: str, _tools: Tools
) -> list[str]:
    return missing_token_baseline(homelab_dir)


def _gate_snapshot(
    _drill_dir: str, _homelab_dir: str, _now: float, snapshot: str, tools: Tools
) -> list[str]:
    unusable = unusable_snapshot_name(snapshot)
    if unusable:
        return unusable
    files = cluster_items(tools, SNAPSHOT_FILES_ARGS, EtcdSnapshotFile.from_item)
    offenders = snapshot_not_restorable(snapshot, files)
    if not offenders:
        # The runner prints nothing for a pass, and the restore command differs per location.
        for copy in files:
            if copy.name == snapshot:
                print(f"  {copy.state()}")
    return offenders


# Order is the runbook's, and the exit code is the position. Append; never reorder.
GATES = (
    Gate(1, "the off-box listing leg is proven", _gate_listing),
    Gate(2, "the cluster token has an off-box baseline", _gate_token),
    Gate(3, "the named snapshot exists and is restorable", _gate_snapshot),
)


def run_gates(
    snapshot: str,
    drill_dir: str | None = None,
    homelab_dir: str | None = None,
    now: float | None = None,
    tools: Tools = DEFAULT_TOOLS,
    out: TextIO = sys.stdout,
    only: int | None = None,
) -> int:
    """Run the gates in order, print one line per gate, and return the exit code.

    `only` restricts the run to the gate of that NUMBER, and does not change the exit code:
    `gate_runner.run_gates` returns `gate.number`, not a position in the sequence it was
    handed, so `--gate 3` still exits 3 on a refusal.
    """
    drill_dir = drill_dir or os.environ.get("ETCD_DRILL_STATE_DIR") or DRILL_STATE_DIR
    homelab_dir = (
        homelab_dir or os.environ.get("HOMELAB_STATE_DIR") or HOMELAB_STATE_DIR
    )
    now = time.time() if now is None else now
    selected = GATES if only is None else tuple(g for g in GATES if g.number == only)
    if not selected:
        print(f"no gate numbered {only} — this runbook has {len(GATES)}", file=out)
        return gate_runner.EX_USAGE
    return gate_runner.run_gates(
        selected, RUNBOOK, drill_dir, homelab_dir, now, snapshot, tools, out=out
    )


def main(argv: list[str] | None = None) -> int:
    """`--gate N` is peeled off here rather than in the shared `cli`.

    `gate_runner.cli` reads any argument starting with `-` as usage, and says in its own
    docstring that no gate script has a flag. That stays true of the shared entry point: this
    script takes its one flag off the front and hands `cli` the positionals it expects, so the
    other gate scripts are untouched and `--bogus` is still usage here.
    """
    argv = sys.argv[1:] if argv is None else argv
    only: int | None = None
    if argv[:1] == ["--gate"]:
        if len(argv) < 2 or not argv[1].isdigit():
            print(__doc__, file=sys.stderr)
            return gate_runner.EX_USAGE
        only, argv = int(argv[1]), argv[2:]
    return gate_runner.cli(
        __doc__ or "", argv, lambda snapshot: run_gates(snapshot, only=only), takes=1
    )
