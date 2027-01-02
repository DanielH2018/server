#!/usr/bin/env python3
"""Revert one service's Longhorn volumes to the snapshot its `<tag>-snapshot` Job took.

DRY RUN BY DEFAULT. Without --apply it resolves each claim's volume and prints the snapshot a
real run would revert to, and it changes nothing. Every apply is operator-only, and is a step
of *The revert runbook* in docs/recovery/drills/volume-snapshot-drills.md, which starts from the stateful hold's
Discord post. The post prints this command once per claim namespace.

WHAT IT LEAVES BEHIND. It scales every Deployment that mounts a named claim to zero and does
not scale them back. The runbook's resume of `<tag>` applies `last-good`'s spec, which restores
the replicas.

THE ORDER. Every claim's snapshot is found before anything moves, so a missing snapshot on any
claim leaves the service up. Then, per claim: wait for `detached`, attach with
`disableFrontend`, wait for `attached`, check the flag, revert, detach, wait for `detached`.
Longhorn v1.12.1 answers 500 to a revert on a volume with its frontend enabled and on a plainly
detached one. docs/recovery/drills/volume-snapshot-drills.md, *If the revert stops partway*, has the
hand recovery for a run that stops partway. A multi-claim revert is not atomic.

Run from the repo root on daniel-box. A dry run reads through your own kubeconfig, and an apply
needs the root-only one:
    uv run python scripts/backup/volume_revert.py --service <tag> --namespace <ns> \
        --sha <digest8> --claim <pvc> [--claim <pvc>]
    sudo .venv/bin/python -B scripts/backup/volume_revert.py --service <tag> --namespace <ns> \
        --sha <digest8> --claim <pvc> [--claim <pvc>] --apply
"""

import argparse
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from lib.cli_help import ArgumentParser, error
from lib.exit_codes import FAILED, OK, USAGE_ERROR
from lib.longhorn_lib.longhorn_objects import LonghornVolume, VolumeState
from lib.kubectl import MissingKubectl
from lib.operator_kubectl import Kubectl, KubectlFailed, for_mode
from renderer.renderer_lib.snapshot import snapshot_name

LONGHORN_NAMESPACE = "longhorn-system"
APPLY_COMMAND = "scripts/backup/volume_revert.py <the same flags> --apply"
# The worst wait measured was 40.80 s, on a 1 GiB volume. A larger volume is unmeasured.
STATE_TIMEOUT_S = 90
POLL_INTERVAL_S = 2
# The slowest call measured took 0.41 s, on the same 1 GiB volume.
API_TIMEOUT_S = 30
_SHA = re.compile(r"[0-9a-f]{8,}")
_RECOVERY = (
    "docs/recovery/drills/volume-snapshot-drills.md, 'If the revert stops partway', has the hand "
    "recovery."
)


def ready_manager_ip(pods: list, node: str) -> str:
    """The podIP of the first ready longhorn-manager pod on `node`, or "" when there is none.

    Ready is phase `Running` with every container ready. A pod reporting no
    `containerStatuses` is not ready, because its containers have not started.

    Args:
        pods: The `.items` of `kubectl get pods -l app=longhorn-manager -o json`.
        node: The node name, `ansible_hostname` or `hostname`.

    Returns:
        The first match in list order. A terminating pod's object can outlive its container for
        the grace period, so a list taken mid-eviction can carry two pods for one node; the
        readiness check drops the terminating one once its container stops.
    """
    for pod in pods or []:
        spec = pod.get("spec") or {}
        status = pod.get("status") or {}
        if spec.get("nodeName") != node or status.get("phase") != "Running":
            continue
        statuses = status.get("containerStatuses") or []
        if statuses and all(cs.get("ready") for cs in statuses):
            return status.get("podIP") or ""
    return ""


class RevertError(Exception):
    """A step failed, so the revert stopped where it was."""


def snapshot_prefix(service: str, sha: str, claim: str) -> str:
    """The prefix every snapshot of this claim and digest shares, up to its run token.

    The trailing `-` keeps `code-server-config` from matching `code-server-configmap`.
    """
    return snapshot_name(service, sha, claim, token="")


def newest_snapshot(items: list[dict], volume: str, prefix: str) -> str | None:
    """The newest usable snapshot of `volume` under `prefix`, or None.

    Newest by `creationTimestamp`, because CR names are not chronological. Longhorn refuses to
    revert to a `markRemoved` snapshot, and a just-created one can leave the field unset.
    """
    usable = [
        item
        for item in items
        if (item.get("spec") or {}).get("volume") == volume
        and item["metadata"]["name"].startswith(prefix)
        and (item.get("status") or {}).get("markRemoved") is not True
    ]
    if not usable:
        return None
    return max(usable, key=lambda item: item["metadata"]["creationTimestamp"])[
        "metadata"
    ]["name"]


def post_action(
    base: str,
    volume: str,
    action: str,
    body: dict,
    urlopen: Callable = urllib.request.urlopen,
) -> None:
    """POST one action to the Longhorn API, demanding HTTP 200.

    Raises:
        RevertError: the call failed or answered anything else.
    """
    request = urllib.request.Request(
        f"{base}/v1/volumes/{volume}?action={action}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=API_TIMEOUT_S) as response:
            status = response.status
    except (urllib.error.URLError, OSError) as err:
        raise RevertError(f"{action} on {volume}: {err}") from err
    if status != 200:
        raise RevertError(f"{action} on {volume} answered HTTP {status}, not 200")


class Revert:
    """One service's revert: the cluster reads and writes it makes, in order.

    Attributes:
        kubectl: runs kubectl.
        post: posts one Longhorn API action, shaped like `post_action`.
        sleep: waits between polls.
        clock: reads monotonic time for the state waits.
    """

    def __init__(
        self,
        kubectl: Kubectl,
        post: Callable[[str, str, str, dict], None] = post_action,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.kubectl = kubectl
        self.post = post
        self.sleep = sleep
        self.clock = clock

    def _volume(self, volume: str) -> dict:
        return json.loads(
            self.kubectl(
                "-n",
                LONGHORN_NAMESPACE,
                "get",
                "volumes.longhorn.io",
                volume,
                "-o",
                "json",
            )
        )

    def api_base(self, node: str) -> str:
        """The Longhorn API on `node`'s own ready manager pod.

        The NetworkPolicy refuses host traffic to any other node's manager, so the
        `longhorn-backend` ClusterIP is no fallback.

        Raises:
            RevertError: this node runs no ready manager pod.
        """
        pods = json.loads(
            self.kubectl(
                "-n",
                LONGHORN_NAMESPACE,
                "get",
                "pod",
                "-l",
                "app=longhorn-manager",
                "--field-selector",
                f"spec.nodeName={node}",
                "-o",
                "json",
            )
        )["items"]
        ip = ready_manager_ip(pods, node)
        if not ip:
            raise RevertError(
                f"no ready longhorn-manager pod on {node}, so the Longhorn API is unreachable "
                "from here. Nothing has been changed."
            )
        return f"http://{ip}:9500"

    def find(
        self, namespace: str, service: str, sha: str, claim: str
    ) -> tuple[str, str]:
        """(volume, snapshot) for one claim, read before anything moves.

        Raises:
            RevertError: the claim is unbound or no snapshot matches.
        """
        volume = self.kubectl(
            "-n",
            namespace,
            "get",
            "pvc",
            claim,
            "-o",
            "jsonpath={.spec.volumeName}",
        ).strip()
        if not volume:
            raise RevertError(
                f"PVC {namespace}/{claim} has no spec.volumeName: it is still Pending. "
                "Nothing has been changed."
            )
        prefix = snapshot_prefix(service, sha, claim)
        items = json.loads(
            self.kubectl(
                "-n",
                LONGHORN_NAMESPACE,
                "get",
                "snapshots.longhorn.io",
                "-o",
                "json",
            )
        )["items"]
        snapshot = newest_snapshot(items, volume, prefix)
        if snapshot is None:
            raise RevertError(
                f"no snapshot named '{prefix}*' exists for Longhorn volume {volume} "
                f"({namespace}/{claim}). This revision never took one, or a retention pass "
                "deleted it. Nothing has been changed, and this script will not guess."
            )
        return volume, snapshot

    def mounters(self, namespace: str, claims: list[str]) -> list[str]:
        """The Deployments in `namespace` whose pod template mounts any of `claims`, sorted.

        Raises:
            RevertError: no Deployment mounts them, so scaling to zero would not free a volume.
        """
        items = json.loads(
            self.kubectl("-n", namespace, "get", "deployment", "-o", "json")
        )["items"]
        wanted = set(claims)
        names = sorted(
            d["metadata"]["name"]
            for d in items
            if wanted
            & {
                (v.get("persistentVolumeClaim") or {}).get("claimName")
                for v in d["spec"]["template"]["spec"].get("volumes") or []
            }
        )
        if not names:
            raise RevertError(
                f"no Deployment in {namespace} mounts {', '.join(claims)}, so there is nothing "
                "to scale down before the revert. Nothing has been changed."
            )
        return names

    def wait_for_state(self, volume: str, state: VolumeState) -> dict:
        """Poll until `volume` reads `state`, and return the volume.

        A failed read polls again, because stopping here for an API-server blip strands the
        volume in maintenance mode.

        Raises:
            RevertError: the state did not arrive within STATE_TIMEOUT_S.
        """
        deadline = self.clock() + STATE_TIMEOUT_S
        while True:
            try:
                found = self._volume(volume)
            except KubectlFailed as err:
                seen = f"could not be read ({err})"
            else:
                current = LonghornVolume.from_item(found).state
                if current is state:
                    return found
                seen = f"reads '{current}'"
            if self.clock() >= deadline:
                raise RevertError(
                    f"volume {volume} {seen}, not '{state}', after "
                    f"{STATE_TIMEOUT_S}s. {_RECOVERY}"
                )
            self.sleep(POLL_INTERVAL_S)

    def revert_volume(self, base: str, node: str, volume: str, snapshot: str) -> None:
        """Attach `volume` in maintenance mode, revert it to `snapshot`, and detach it.

        The attach and the detach both omit `attachmentID`. Longhorn keys the attachment ticket
        on that field, so sending it on only one call leaves the volume attached.

        Raises:
            RevertError: a call failed, or a state or the frontend flag came back wrong.
        """
        self.wait_for_state(volume, VolumeState.DETACHED)
        self.post(base, volume, "attach", {"hostId": node, "disableFrontend": True})
        attached = self.wait_for_state(volume, VolumeState.ATTACHED)
        if (attached.get("spec") or {}).get("disableFrontend") is not True:
            raise RevertError(
                f"volume {volume} attached with its frontend enabled, so a revert would "
                f"answer HTTP 500. {_RECOVERY}"
            )
        # A 200 means the engine did the revert, so no state check follows it.
        self.post(base, volume, "snapshotRevert", {"name": snapshot})
        self.post(base, volume, "detach", {})
        # A 200 detach proves only that the request was accepted.
        self.wait_for_state(volume, VolumeState.DETACHED)

    def run(
        self,
        namespace: str,
        service: str,
        sha: str,
        claims: list[str],
        node: str,
        apply: bool,
    ) -> None:
        """Revert every claim under --apply, or print what would be reverted.

        Raises:
            RevertError: the first step that failed. Its message says what state it left.
            KubectlFailed: a kubectl call failed.
        """
        base = self.api_base(node)
        found = [(c, *self.find(namespace, service, sha, c)) for c in claims]
        deployments = self.mounters(namespace, claims)
        for claim, volume, snapshot in found:
            print(f"{claim}: volume {volume}, snapshot {snapshot}")
        down = ", ".join(f"deployment/{d}" for d in deployments)
        if not apply:
            print(
                f"dry run: nothing changed. --apply scales {down} to zero and reverts."
            )
            return
        for deployment in deployments:
            self.kubectl(
                "-n", namespace, "scale", f"deployment/{deployment}", "--replicas=0"
            )
        for claim, volume, snapshot in found:
            try:
                self.revert_volume(base, node, volume, snapshot)
            except (RevertError, KubectlFailed) as err:
                raise RevertError(
                    f"{claim}: {err} {down} is at zero replicas, and a claim before this "
                    "one may already be reverted."
                ) from err
            print(f"{claim}: reverted to {snapshot}")
        print(f"{down} stays at zero replicas until the runbook resumes {service}.")


def main(
    argv: list[str] | None = None,
    kubectl: Kubectl | None = None,
    post: Callable[[str, str, str, dict], None] = post_action,
    sleep: Callable[[float], None] = time.sleep,
    hostname: Callable[[], str] = socket.gethostname,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Parse the flags and run the revert.

    Args:
        argv: the command line; None reads `sys.argv`.
        kubectl: replaces the real runner, for a test.
        post: posts one Longhorn API action.
        sleep: waits between polls.
        hostname: reads this node's name, which is the Longhorn node name up to the first dot.
        clock: reads monotonic time for the state waits.

    Returns:
        OK when it reverted or would revert, FAILED on a refusal or a failed step, and
        USAGE_ERROR on a bad flag.
    """
    parser = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--service", required=True, help="the tag whose snapshot Job took the snapshots"
    )
    parser.add_argument(
        "--namespace", default="homelab", help="the claims' and Deployments' namespace"
    )
    parser.add_argument(
        "--sha", required=True, help="the digest8 the hold post prints, used verbatim"
    )
    parser.add_argument(
        "--claim", action="append", required=True, help="a PVC name; repeat for each"
    )
    parser.add_argument(
        "--apply", action="store_true", help="revert; without it nothing changes"
    )
    args = parser.parse_args(argv)
    if not _SHA.fullmatch(args.sha):
        error(f"--sha takes eight or more lowercase hex digits, not {args.sha!r}")
        return USAGE_ERROR
    try:
        Revert(kubectl or for_mode(args.apply, APPLY_COMMAND), post, sleep, clock).run(
            args.namespace,
            args.service,
            args.sha,
            args.claim,
            hostname().split(".")[0],
            args.apply,
        )
    except (RevertError, KubectlFailed, MissingKubectl, ValueError) as err:
        error(str(err))
        return FAILED
    return OK


if __name__ == "__main__":
    sys.exit(main())
