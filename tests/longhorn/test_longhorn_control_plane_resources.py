"""Each patch under the `longhorn` role's `files/patches/` holds the value of its defaults key.

A kustomize patch is copied verbatim and cannot read a variable. Upstream ships every container
with no `resources`, which gives BestEffort QoS and oom_score_adj 1000. The manager, the global
manager and the CSI components take only a memory request, because a limit set too low would turn
an OOM-by-badness kill into a cgroup-cap kill. The containers outside the storage data path take
requests and limits. `tests/k8s/workloads/test_namespace_resource_defaults.py` holds which vendored
container may lack which key.

Run: uv run pytest tests/longhorn/test_longhorn_control_plane_resources.py
"""

import json

import pytest
from _k8s_render import rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object

from lib.repo_paths import K8S_ROLES

LONGHORN_ROLE = K8S_ROLES / "longhorn"
LONGHORN_DEFAULT_VALUES: dict = as_object(
    yaml_fast.safe_load((LONGHORN_ROLE / "defaults" / "main.yml").read_text()),
    "defaults/main.yml",
)
UPSTREAM = LONGHORN_ROLE / "files" / "upstream" / "longhorn.yaml"
PATCHES = LONGHORN_ROLE / "files" / "patches"
MANAGER_DAEMONSET = ("DaemonSet", "longhorn-manager", "longhorn-system")


def _max_unavailable(daemonset: dict) -> object:
    strategy = daemonset["spec"].get("updateStrategy") or {}
    return (strategy.get("rollingUpdate") or {}).get("maxUnavailable")


def _target_of(doc: dict) -> tuple:
    meta = doc.get("metadata") or {}
    return (doc.get("kind"), meta.get("name"), meta.get("namespace"))


def _docs(path) -> list[dict]:
    return [d for d in yaml_fast.safe_load_all(path.read_text()) if isinstance(d, dict)]


def _upstream(target: tuple) -> dict:
    (doc,) = [d for d in _docs(UPSTREAM) if _target_of(d) == target]
    return doc


def test_the_manager_daemonset_rolls_one_pod_at_a_time():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    # The manager pods serve the admission webhook; upstream's `maxUnavailable: 100%` replaces both
    # at once, failing claim dry runs. One pod down at a time keeps the other serving.
    patches = [d for path in sorted(PATCHES.glob("*.y*ml")) for d in _docs(path)]
    assert _max_unavailable(_upstream(MANAGER_DAEMONSET)) == "100%"
    patched = [
        _max_unavailable(d) for d in patches if _target_of(d) == MANAGER_DAEMONSET
    ]
    assert [value for value in patched if value is not None] == [1]


CSI_SETTING = "system-managed-csi-components-resource-limits"


def _csi_setting_value() -> dict:
    """The parsed `value` of the CSI resource Setting in the `longhorn` role's render."""
    for _role, _tpl, doc in rendered_role_docs("longhorn"):
        if doc.get("kind") == "Setting" and doc["metadata"]["name"] == CSI_SETTING:
            assert isinstance(doc["value"], str), "a Setting's value is a string"
            return json.loads(doc["value"])
    raise AssertionError(
        "the longhorn render holds no system-managed-csi-components-resource-limits Setting; "
        "without it the CSI components run BestEffort"
    )


def _request(key: str) -> dict:
    return {"requests": {"memory": str(LONGHORN_DEFAULT_VALUES[key])}}


def test_the_csi_setting_requests_the_defaults_values_for_every_csi_component():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    # Exact equality: longhorn-manager compares each entry with the live `resources`, so an extra
    # `limits: {}` rolls the object every tick.
    sidecar = _request("k3s_longhorn_csi_sidecar_memory_request")
    node_sidecar = _request("k3s_longhorn_csi_node_sidecar_memory_request")
    assert _csi_setting_value() == {
        "csi-attacher": sidecar,
        "csi-provisioner": sidecar,
        "csi-resizer": sidecar,
        "csi-snapshotter": sidecar,
        "longhorn-csi-plugin": _request("k3s_longhorn_csi_plugin_memory_request"),
        "node-driver-registrar": node_sidecar,
        "longhorn-liveness-probe": node_sidecar,
    }


def _env(workload: dict, container: str) -> dict:
    """The literal environment variables of `container`, by name."""
    (found,) = [
        c
        for c in workload["spec"]["template"]["spec"]["containers"]
        if c["name"] == container
    ]
    return {e["name"]: e.get("value") for e in found.get("env", [])}


def test_the_driver_deployer_patch_sets_every_csi_sidecar_replica_count():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    (doc,) = _docs(PATCHES / "longhorn-driver-deployer.yaml")
    count = str(LONGHORN_DEFAULT_VALUES["k3s_longhorn_csi_sidecar_replicas"])
    expected = {
        f"CSI_{sidecar}_REPLICA_COUNT": count
        for sidecar in ("ATTACHER", "PROVISIONER", "RESIZER", "SNAPSHOTTER")
    }
    # Upstream sets none, so a refresh that adds one fails here, since the two would merge.
    upstream = _env(_upstream(_target_of(doc)), "longhorn-driver-deployer")
    assert not expected.keys() & upstream.keys()
    assert _env(doc, "longhorn-driver-deployer") == expected


def _patched_field(workload: dict, container: str | None) -> object:
    """The `resources` of `container`, or the workload's replica count for None."""
    if container is None:
        return workload["spec"]["replicas"]
    pod = workload["spec"]["template"]["spec"]
    (found,) = [
        c
        for c in [*pod.get("initContainers", []), *pod["containers"]]
        if c["name"] == container
    ]
    return found.get("resources")


MANAGER = "k3s_longhorn_manager_memory_request"
GLOBAL_MANAGER = "k3s_longhorn_global_manager"
DRIVER = "k3s_longhorn_driver_deployer"


@pytest.mark.parametrize(
    ("patch", "container", "key"),
    [
        ("longhorn-manager", "longhorn-manager", MANAGER),
        (
            "longhorn-global-manager",
            "longhorn-global-manager",
            f"{GLOBAL_MANAGER}_memory_request",
        ),
        ("longhorn-global-manager", None, f"{GLOBAL_MANAGER}_replicas"),
        ("longhorn-ui", "longhorn-ui", "k3s_longhorn_ui_resources"),
        ("longhorn-driver-deployer", "longhorn-driver-deployer", f"{DRIVER}_resources"),
        (
            "longhorn-driver-deployer",
            "wait-longhorn-manager",
            f"{DRIVER}_wait_resources",
        ),
        (
            "longhorn-manager-pre-pull",
            "pre-pull-share-manager-image",
            "k3s_longhorn_share_manager_pre_pull_resources",
        ),
    ],
    ids=lambda value: str(value).removeprefix("k3s_longhorn_"),
)
def test_each_patch_holds_the_value_of_its_defaults_key(
    patch: str, container: str | None, key: str
) -> None:
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    (doc,) = _docs(PATCHES / f"{patch}.yaml")
    # Upstream's own value: a refresh that sets one fails here, since the two would merge.
    upstream = _patched_field(_upstream(_target_of(doc)), container)
    assert upstream == (None if container else 3)
    expected = LONGHORN_DEFAULT_VALUES[key]
    if key.endswith("_memory_request"):
        # Exact equality: a limit beside the request fails.
        expected = _request(key)
    assert _patched_field(doc, container) == expected
