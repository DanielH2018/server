"""Snapshot a flux-owned role's claims before Flux applies its revision, then prune the old ones.

The Job `snapshot-<tag>-<spec digest8>` runs this in `flux-system`, as the only work of the
Kustomization `<tag>-snapshot`, which `<tag>` depends on (target slice D5, *Snapshots as a Job
per role revision (D5.2a)*). It keeps every check the retired volume-snapshot task
`tasks/claim.yml` made. Every claim is resolved, named and checked against its snapshot-space
cap before any snapshot is created, so a failing claim leaves nothing behind. Then, per claim, it
creates `autodeploy-<tag>-<digest8>-<claim>-<token>`, waits for `readyToUse`, and prunes that
claim's `autodeploy-<tag>-` snapshots down to the retention window.

Each snapshot records the app image of the revision it precedes, in the annotation
`IMAGE_ANNOTATION`. The prune reads it to spare the snapshot from before the app's last update,
which takes one of the window's places (`retained`).

A claim whose newest `autodeploy-<tag>-` snapshot is ready and carries this revision's
`<digest8>` keeps it: the Job creates and prunes nothing for that claim, and no cap can fail it.
So a run that only a change to this script or its image started costs no recovery point. A kept
snapshot that does not record this revision's app image gets the annotation: the same
`<digest8>` is the same manifests, so the image is known. When the snapshot list cannot be
read, every claim takes a snapshot.

A claim whose PVC is absent live is new in this revision when `<tag>`'s `status.inventory`
does not list it, because `<tag>` has never applied it and it holds no data. The Job skips it
and logs the skip. A PVC the inventory lists and the cluster lacks fails the Job, naming it.

The Job's environment carries the inputs, and its spec digest covers them:
`SNAPSHOT_TAG`, `SNAPSHOT_DIGEST8`, `SNAPSHOT_CLAIMS` (a JSON list of
`{name, namespace, image}`), `SNAPSHOT_RETAIN`, `SNAPSHOT_TIMEOUT` and `SNAPSHOT_POLL`, the last
two in seconds. It reaches the API server with the pod's ServiceAccount token, through `flux_job_kube`, and the API
server's CA reaches `urlopen` through `SSL_CERT_FILE`, which the Job sets. Standard library
only. Exit 0 when every claim is snapshotted, kept or skipped, 1 on the first failure, naming it.

Run: python3 flux_snapshot.py (in the Job; it takes no arguments)
     uv run pytest scripts/renderer/tests/flux_jobs/test_flux_snapshot.py
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from flux_job_kube import Kube

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
LONGHORN = "/apis/longhorn.io/v1beta2/namespaces/longhorn-system"
KUSTOMIZATIONS = (
    "/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/flux-system/kustomizations"
)
LONGHORN_DRIVER = "driver.longhorn.io"
# `volume-snapshot`'s run token: the UTC time the Job's pod starts.
TOKEN_FORMAT = "%Y%m%d%H%M%S"
# Longhorn's delete webhook refuses a longer name, so nothing could prune the snapshot.
NAME_LIMIT = 63
# The newest, the one before it, which a revert needs because a rollback snapshots and prunes
# first, and the one from before the app's last update.
RETAIN_FLOOR = 3
# An annotation, because an image ref is no legal label value.
IMAGE_ANNOTATION = "homelab/app-image"


class Failed(Exception):
    """A check failed; the message names the claim and what to do."""


@dataclass(frozen=True)
class Claim:
    """One PVC to snapshot.

    Attributes:
        name: The PVC's name.
        namespace: The PVC's namespace.
        image: The app image that writes the volume in the revision being deployed.
    """

    name: str
    namespace: str
    image: str


@dataclass(frozen=True)
class Config:
    tag: str
    digest8: str
    claims: tuple[Claim, ...]
    retain: int
    timeout: float
    poll: float

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        claims = json.loads(env["SNAPSHOT_CLAIMS"])
        return cls(
            env["SNAPSHOT_TAG"],
            env["SNAPSHOT_DIGEST8"],
            tuple(Claim(c["name"], c["namespace"], c["image"]) for c in claims),
            int(env["SNAPSHOT_RETAIN"]),
            float(env["SNAPSHOT_TIMEOUT"]),
            float(env["SNAPSHOT_POLL"]),
        )


@dataclass(frozen=True)
class Snapshot:
    """One Snapshot CR.

    Attributes:
        name: The CR's name.
        volume: The Longhorn volume it is a snapshot of.
        created: Its `creationTimestamp`, which sorts as text.
        ready: Whether Longhorn reports it `readyToUse`.
        removed: Whether it is `markRemoved`, so Longhorn is already deleting it.
        size: The bytes it holds.
        image: The app image of the revision it precedes, or "" when it records none.
    """

    name: str
    volume: str
    created: str
    ready: bool
    removed: bool
    size: int
    image: str

    @classmethod
    def parse(cls, item: Mapping) -> "Snapshot":
        meta, status = item["metadata"], item.get("status") or {}
        return cls(
            meta["name"],
            str((item.get("spec") or {}).get("volume")),
            meta.get("creationTimestamp") or "",
            status.get("readyToUse") is True,
            bool(status.get("markRemoved")),
            _bytes(status.get("size")),
            (meta.get("annotations") or {}).get(IMAGE_ANNOTATION) or "",
        )


def _ok(status: int, body: dict, what: str) -> dict:
    if status != 200:
        raise Failed(
            f"reading {what} answered HTTP {status}: {body.get('message', '')}"
        )
    return body


def snapshot_name(tag: str, digest8: str, claim: str, token: str) -> str:
    """`autodeploy-<tag>-<digest8>-<claim>-<token>`, `<claim>` less a leading `<tag>-`."""
    short = claim.removeprefix(f"{tag}-") or claim
    return f"autodeploy-{tag}-{digest8}-{short}-{token}"


def inventory(kube: Kube, tag: str) -> set[str] | None:
    """The ids `<tag>`'s `status.inventory` lists, or None when `<tag>` has never applied.

    A 404 or an absent inventory is a tag that has never applied. Any other answer fails, so
    a refused read never reads as "every claim is new".
    """
    status, body = kube.call("GET", f"{KUSTOMIZATIONS}/{tag}")
    if status == 404:
        return None
    entries = (_ok(status, body, f"the Kustomization {tag}").get("status") or {}).get(
        "inventory"
    )
    if entries is None:
        return None
    return {str(e.get("id")) for e in entries.get("entries") or []}


def resolve(
    kube: Kube,
    claim: Claim,
    listed: set[str] | None,
    log: Callable[[str], None],
) -> str | None:
    """The Longhorn volume behind `claim`, or None for a claim new in this revision."""
    label = f"{claim.namespace}/{claim.name}"
    status, pvc = kube.call(
        "GET",
        f"/api/v1/namespaces/{claim.namespace}/persistentvolumeclaims/{claim.name}",
    )
    if status == 404:
        if (
            listed is not None
            and f"{claim.namespace}_{claim.name}__PersistentVolumeClaim" in listed
        ):
            raise Failed(
                f"PVC {label} is gone, and the Kustomization's inventory lists it, so a claim "
                "that held data has been deleted. Stopping before the apply"
            )
        log(
            f"skip {label}: absent live and from the inventory, so it is new in this revision"
        )
        return None
    volume = (_ok(status, pvc, f"PVC {label}").get("spec") or {}).get("volumeName")
    if not volume:
        raise Failed(f"PVC {label} has no spec.volumeName: it is still Pending")
    status, pv = kube.call("GET", f"/api/v1/persistentvolumes/{volume}")
    csi = (_ok(status, pv, f"PV {volume}").get("spec") or {}).get("csi") or {}
    if csi.get("driver") != LONGHORN_DRIVER or not csi.get("volumeHandle"):
        raise Failed(f"PV {volume} of PVC {label} is not a Longhorn volume")
    return str(csi["volumeHandle"])


def _snapshots(kube: Kube) -> list[Snapshot] | None:
    """Every Snapshot CR, or None when the list cannot be read."""
    try:
        status, body = kube.call("GET", f"{LONGHORN}/snapshots")
        if status != 200:
            return None
        return [Snapshot.parse(item) for item in body.get("items") or []]
    except Exception:
        # A body cut off early raises `http.client.IncompleteRead`, which is no OSError. The Job
        # census refuses the import that would name it.
        return None


def newest_first(
    snapshots: Iterable[Snapshot], volume: str, tag: str
) -> list[Snapshot]:
    """The `autodeploy-<tag>-` snapshots of `volume`, newest first, `markRemoved` ones included."""
    return sorted(
        (
            s
            for s in snapshots
            if s.volume == volume and s.name.startswith(f"autodeploy-{tag}-")
        ),
        key=lambda s: (s.created, s.name),
        reverse=True,
    )


def covering(
    snapshots: Iterable[Snapshot], volume: str, tag: str, digest8: str, claim: str
) -> Snapshot | None:
    """The snapshot that already precedes `digest8` on `volume`, or None when one is due.

    Only the newest one can answer. An older one of the same `digest8` predates whatever ran in
    between, so a newest one that is unready or being deleted means a new snapshot.
    """
    newest = next(iter(newest_first(snapshots, volume, tag)), None)
    if (
        newest is None
        or not newest.ready
        or newest.removed
        or not newest.name.startswith(snapshot_name(tag, digest8, claim, token=""))
    ):
        return None
    return newest


def retained(live: Sequence[Snapshot], image: str, window: int) -> list[Snapshot]:
    """The `window` snapshots of one volume that a prune keeps while `image` is being deployed.

    One is from before the app's last update: going back from the newest, the last ready
    snapshot before the first that records another image. The others are the newest.

    A snapshot that records no image does not stop the walk. So among only such snapshots the
    oldest is kept: if any of them precedes the last update, the oldest does.

    Args:
        live: The volume's snapshots, newest first, none of them `markRemoved`.
        image: The app image of the revision being deployed.
        window: How many to keep.
    """
    kept = list(live[:window])
    spared = None
    for snapshot in live:
        if snapshot.image not in (image, ""):
            break
        if snapshot.ready:
            spared = snapshot
    if spared is not None and spared not in kept:
        kept[-1] = spared
    return kept


def _bytes(value: object) -> int:
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() else 0


def check_cap(
    kube: Kube,
    volume: str,
    snapshots: Iterable[Snapshot],
    label: str,
    log: Callable[[str], None],
) -> None:
    """Fail only when the volume's numbers positively say its snapshot-space cap is full.

    A reached cap latches, because Longhorn refuses new snapshots rather than pruning, so
    without this check every later revision would hold on a bare readiness timeout.
    """
    status, body = kube.call("GET", f"{LONGHORN}/volumes/{volume}")
    # DECIDED: this gate FAILS OPEN, as `claim.yml`'s marker on the same gate explains. `"0"`
    # is Longhorn's uncapped value and the fleet default, an absent field reads empty, and a
    # read that fails or matches nothing reads as no cap. A gate in front of every snapshot
    # role, guarding a hazard nobody can reach today, must never turn a bad read into a
    # fleet-wide deploy stop.
    cap = (
        _bytes((body.get("spec") or {}).get("snapshotMaxSize")) if status == 200 else 0
    )
    if not cap:
        return
    used = sum(
        s.size
        for s in snapshots
        if s.volume == volume and s.name != "volume-head" and not s.removed
    )
    if used >= cap:
        raise Failed(
            f"Longhorn volume {volume} ({label}) is at its snapshot-space cap: {used} bytes "
            f"of snapshots against a spec.snapshotMaxSize of {cap} bytes, {max(cap - used, 0)} "
            "bytes of headroom. Longhorn refuses new snapshots rather than pruning. Delete "
            "some of this volume's snapshots, then delete this failed Job so Flux creates it "
            "again; Flux never re-runs a failed Job under the same name"
        )
    log(f"{label}: {used} of {cap} snapshot bytes used")


def create(kube: Kube, name: str, volume: str, image: str) -> None:
    """Create the Snapshot CR `name`; an existing one fails and is never adopted."""
    body = {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "Snapshot",
        "metadata": {
            "name": name,
            "namespace": "longhorn-system",
            "annotations": {IMAGE_ANNOTATION: image},
        },
        "spec": {"volume": volume, "createSnapshot": True},
    }
    status, answer = kube.call("POST", f"{LONGHORN}/snapshots", body)
    if status == 409:
        raise Failed(
            f"Snapshot CR longhorn-system/{name} already exists. It is another run's recovery "
            "point or a markRemoved one, so it is never adopted. The Job's retry starts at "
            "least a second later and takes another token"
        )
    if status not in (200, 201):
        raise Failed(
            f"creating Snapshot {name} answered HTTP {status}: {answer.get('message', '')}"
        )


def record_image(kube: Kube, name: str, image: str, log: Callable[[str], None]) -> None:
    """Write `image` on the snapshot `name`; a failure is logged and never stops the deploy."""
    body = {"metadata": {"annotations": {IMAGE_ANNOTATION: image}}}
    try:
        status, _ = kube.call("PATCH", f"{LONGHORN}/snapshots/{name}", body)
        failure = "" if status == 200 else f"HTTP {status}"
    except Exception as err:
        failure = repr(err)
    if failure:
        log(f"{name} does not record its app image: {failure}")


def wait_ready(
    kube: Kube,
    name: str,
    volume: str,
    cfg: Config,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    deadline = clock() + cfg.timeout
    while True:
        status, body = kube.call("GET", f"{LONGHORN}/snapshots/{name}")
        # A refused or vanished read is no readiness answer, so it fails at once instead of polling
        # out to a timeout.
        state = _ok(status, body, f"Snapshot {name}").get("status") or {}
        if state.get("readyToUse") is True:
            return
        if clock() >= deadline:
            _, vol = kube.call("GET", f"{LONGHORN}/volumes/{volume}")
            raise Failed(
                f"Snapshot {name} of volume {volume} did not report readyToUse within "
                f"{cfg.timeout:g}s (readyToUse={state.get('readyToUse')}, "
                f"markRemoved={state.get('markRemoved')}, volume state "
                f"{(vol.get('status') or {}).get('state') or 'unknown'}). Stopping before "
                "the apply, which would otherwise run with no way back"
            )
        sleep(cfg.poll)


def prune(
    kube: Kube,
    name: str,
    volume: str,
    image: str,
    cfg: Config,
    log: Callable[[str], None],
) -> None:
    """Delete this claim's live `autodeploy-<tag>-` snapshots that `retained` does not keep.

    A `markRemoved` CR is already being deleted, so it never counts toward the window.
    """
    snapshots = _snapshots(kube)
    if snapshots is None:
        raise Failed(
            f"listing the snapshots of volume {volume} failed; nothing was deleted"
        )
    live = [s for s in newest_first(snapshots, volume, cfg.tag) if not s.removed]
    if all(s.name != name for s in live):
        raise Failed(
            f"the snapshot listing for volume {volume} lacks {name}, which this run just "
            f"created and waited for. The listing is the input to a delete, so nothing was "
            f"deleted. It read {len(live)} live snapshot(s) with prefix autodeploy-{cfg.tag}-"
        )
    kept = retained(live, image, max(cfg.retain, RETAIN_FLOOR))
    # Oldest first: when a delete fails, the copy that ends the walk in `retained` is still there.
    for old in reversed([s.name for s in live if s not in kept]):
        status, body = kube.call("DELETE", f"{LONGHORN}/snapshots/{old}")
        if status not in (200, 202, 404):
            raise Failed(
                f"deleting Snapshot {old} answered HTTP {status}: {body.get('message', '')}"
            )
        log(f"pruned {old}")


def run(
    kube: Kube,
    cfg: Config,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Callable[[str], None] = print,
) -> None:
    """Snapshot every claim of `cfg` that lacks one; raise `Failed` on the first failed check."""
    token = now().strftime(TOKEN_FORMAT)
    listed = inventory(kube, cfg.tag)
    snapshots = _snapshots(kube)
    if snapshots is None:
        log("the snapshot list could not be read, so every claim takes a snapshot")
        snapshots = []
    planned = []
    for claim in cfg.claims:
        label = f"{claim.namespace}/{claim.name}"
        name = snapshot_name(cfg.tag, cfg.digest8, claim.name, token)
        if len(name.encode()) > NAME_LIMIT:
            raise Failed(
                f"the snapshot name {name} is {len(name.encode())} bytes, over Longhorn's "
                f"{NAME_LIMIT}-byte delete limit; shorten the tag or the claim name"
            )
        volume = resolve(kube, claim, listed, log)
        if volume is None:
            continue
        kept = covering(snapshots, volume, cfg.tag, cfg.digest8, claim.name)
        if kept:
            log(f"{label}: kept {kept.name}, taken before this same version")
            if kept.image != claim.image:
                record_image(kube, kept.name, claim.image, log)
            continue
        check_cap(kube, volume, snapshots, label, log)
        planned.append((name, volume, claim.image, label))
    for name, volume, image, label in planned:
        create(kube, name, volume, image)
        wait_ready(kube, name, volume, cfg, sleep, clock)
        prune(kube, name, volume, image, cfg, log)
        log(f"{label}: {name} is ready")


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.parse_args(argv)
    cfg = Config.from_env(os.environ if env is None else env)
    kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    try:
        run(kube, cfg)
    except Failed as err:
        print(f"snapshot-{cfg.tag}: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
