"""system-upgrade's verify Job: one node's installed k3s binary against the release's sha256.

`k8s/roles/system-upgrade/builder.py:verify` builds one Job per node in `system_upgrade_nodes`, and the renderer emits
them into `system-upgrade-verify`, which Flux applies once `flux/system-upgrade` reads Ready,
so after the Plans finished at the pin (H6, *The installed binary matches the release*).

The Job reads its node's `kubeletVersion` through the API as `k3s-plan` and executes no host
binary. A node on another version than `K3S_VERSION` reads pending, with a note and exit 0,
because a hold can leave a node on the old version while the pin moved. The Job is complete
then, and Flux runs it again only after someone deletes it, so the note says to. A node at the pinned
version whose binary hashes to another sum fails, naming the node and both sums. Any read
error fails.

The node's k3s binary arrives read-only by hostPath at `K3S_BINARY`. The script is
this role's own, not one the host package ships: the Job census admits only a script from a
mounted ConfigMap that connects through `flux_job_connect`.

Inputs come from the Job's environment: `NODE_NAME`, `K3S_VERSION`, `K3S_SHA256` and
`K3S_BINARY`. Exit 0 when the binary matches or the node is pending, 1 otherwise.

Run: python3 system_upgrade_verify.py (in the Job; it takes no arguments but --help)
     uv run pytest k8s/roles/system-upgrade/tests/test_system_upgrade_verify.py
"""

import functools
import hashlib
import sys
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path

from flux_job_kube import Kube
from flux_job_verify import Failed, main

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"


def read_node(name: str, kube: Kube) -> dict:
    """The live Node `name`, parsed.

    Raises:
        Failed: The API server answered anything but 200.
    """
    status, body = kube.call("GET", f"/api/v1/nodes/{urllib.parse.quote(name)}")
    if status != 200:
        raise Failed(f"reading node {name} answered HTTP {status}")
    return body


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check(node: dict, env: Mapping[str, str]) -> str:
    """The report line for one node.

    Raises:
        Failed: The node reports no version, or runs the pin and its binary hashes to
            another sum, or the binary cannot be read.
    """
    name, version = env["NODE_NAME"], env["K3S_VERSION"]
    want = env["K3S_SHA256"].lower()
    running = str(
        ((node.get("status") or {}).get("nodeInfo") or {}).get("kubeletVersion", "")
    )
    if not running:
        raise Failed(f"node {name} reports no kubeletVersion")
    # SUC writes `+` as `-` (`MungeVersion`), so either form names the pin.
    if running.replace("+", "-") != version.replace("+", "-"):
        return (
            f"node {name} runs {running}, not {version}: pending, its binary is unchecked; "
            f"once it runs {version}, delete this Job and Flux runs the check"
        )
    try:
        got = file_sha256(env["K3S_BINARY"])
    except OSError as err:
        raise Failed(f"node {name}: cannot read the k3s binary: {err}") from err
    if got != want:
        raise Failed(
            f"node {name}: the k3s binary hashes to {got}, the release's sum for "
            f"{version} is {want}"
        )
    return f"node {name} runs {version}, and its k3s binary matches {want}"


def run(env: Mapping[str, str], read: Callable[[str], dict]) -> list[str]:
    """Read the Job's node through `read(name)` and check it; the one report line.

    Raises:
        Failed: The read or the check failed.
    """
    return [check(read(env["NODE_NAME"]), env)]


def _run_in_pod(env: Mapping[str, str]) -> list[str]:
    kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    return run(env, functools.partial(read_node, kube=kube))


if __name__ == "__main__":
    sys.exit(main("system-upgrade-verify", __doc__, _run_in_pod))
