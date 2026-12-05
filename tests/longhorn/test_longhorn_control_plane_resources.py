#!/usr/bin/env python3
"""longhorn-manager must carry a memory REQUEST and no LIMIT.

Upstream's deploy/longhorn.yaml ships it at `resources: {}` — BestEffort QoS, oom_score_adj
1000 — so the kernel eats the storage control plane first under any memory pressure. The
manager's fix is the `longhorn` role's kustomize patch (H1.5a), which Flux applies with the
object it patches. The csi-* sidecars are not in the upstream file: longhorn-driver-deployer
creates them at runtime, and longhorn-manager sets their `resources` from the
`system-managed-csi-components-resource-limits` Setting the same role renders. The
Setting tests below hold it to the same rule, and it carries the longhorn-csi-plugin
DaemonSet's three containers too. longhorn-global-manager, the Deployment v1.13
added, has its own patch and tests. The manager DaemonSet's update strategy has its
own patch too, which rolls one pod at a time so the admission webhook stays served.

The manager, the global manager and the CSI components take only a request, never a limit: a
limit set too low turns "killed by OOM badness" into "killed by cgroup cap" — a different
failure mode this design rejects. `test_a_patch_carrying_a_
limits_key_is_rejected` is the pair proving this guard can actually go red rather than
passing on any resources block it is handed.

The containers outside the storage data path take requests AND limits: longhorn-ui,
longhorn-driver-deployer and its init container, and the manager DaemonSet's pre-pull sidecar
Restarting any of them touches no volume, so a generous limit costs nothing.

Run: uv run pytest tests/longhorn/test_longhorn_control_plane_resources.py
"""

import json

import pytest
from _helpers import besteffort_workloads
from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.json_types import as_object

from lib.repo_paths import K8S_ROLES

LONGHORN_ROLE = K8S_ROLES / "longhorn"
LONGHORN_DEFAULT_VALUES: dict = as_object(
    yaml_fast.safe_load((LONGHORN_ROLE / "defaults" / "main.yml").read_text()),
    "defaults/main.yml",
)
MANAGER_PATCH = LONGHORN_ROLE / "files" / "patches" / "longhorn-manager.yaml"
GLOBAL_MANAGER_PATCH = (
    LONGHORN_ROLE / "files" / "patches" / "longhorn-global-manager.yaml"
)
UPSTREAM = LONGHORN_ROLE / "files" / "upstream" / "longhorn.yaml"
PATCHES = LONGHORN_ROLE / "files" / "patches"
MANAGER_DAEMONSET = ("DaemonSet", "longhorn-manager", "longhorn-system")


def _container_resources(patch_doc):
    containers = patch_doc["spec"]["template"]["spec"]["containers"]
    assert len(containers) == 1, "patch must touch exactly one named container"
    return containers[0]["resources"]


def _assert_request_only(resources):
    """The shared assertion: a memory request, and nothing under `limits`."""
    assert "memory" in resources.get("requests", {}), (
        "resources block carries no memory request: %r" % resources
    )
    assert "limits" not in resources, (
        "resources block carries a limit (%r) — a limit set too low turns an OOM-by-badness "
        "kill into an OOM-by-cgroup-cap kill, which #1243's diagnosis explicitly rejected"
        % resources
    )


def _manager_patch() -> dict:
    return as_object(
        yaml_fast.safe_load(MANAGER_PATCH.read_text()), "longhorn-manager.yaml"
    )


def _upstream_targets() -> set:
    docs: list[dict] = [
        d for d in yaml_fast.safe_load_all(UPSTREAM.read_text()) if isinstance(d, dict)
    ]
    return {
        (d["kind"], d["metadata"]["name"], d["metadata"].get("namespace")) for d in docs
    }


def _target(patch: dict) -> tuple:
    return (patch["kind"], patch["metadata"]["name"], patch["metadata"]["namespace"])


def test_manager_patch_targets_the_daemonset_the_upstream_file_declares():
    # Kustomize refuses a build whose patch matches nothing.
    assert _target(_manager_patch()) in _upstream_targets()


def test_manager_patch_sets_a_request_and_no_limit():
    resources = _container_resources(_manager_patch())
    _assert_request_only(resources)


def test_manager_patch_holds_the_value_of_the_defaults_key():
    # A kustomize patch is copied verbatim and cannot read a variable, so the key in the role's
    # defaults is only as true as this test makes it.
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    resources = _container_resources(_manager_patch())
    assert resources["requests"]["memory"] == str(
        LONGHORN_DEFAULT_VALUES["k3s_longhorn_manager_memory_request"]
    )


def test_manager_patch_names_the_longhorn_manager_container():
    containers = _manager_patch()["spec"]["template"]["spec"]["containers"]
    assert containers[0]["name"] == "longhorn-manager"


def test_a_patch_carrying_a_limits_key_is_rejected():
    """THE RED PROOF: _assert_request_only must fail closed on a resources block with a limit.

    Without this, the two accept-side tests above could pass by construction — the shared
    assertion could be checking nothing at all and every real patch would still read green.
    """
    with pytest.raises(AssertionError, match="limit"):
        _assert_request_only(
            {"requests": {"memory": "256Mi"}, "limits": {"memory": "256Mi"}}
        )


def test_a_patch_missing_a_request_is_rejected():
    with pytest.raises(AssertionError, match="memory request"):
        _assert_request_only({})


def _global_manager_patch() -> dict:
    return as_object(
        yaml_fast.safe_load(GLOBAL_MANAGER_PATCH.read_text()),
        "longhorn-global-manager.yaml",
    )


def test_global_manager_patch_targets_the_deployment_the_upstream_file_declares():
    assert _target(_global_manager_patch()) == (
        "Deployment",
        "longhorn-global-manager",
        "longhorn-system",
    )
    assert _target(_global_manager_patch()) in _upstream_targets()


def test_global_manager_patch_names_the_global_manager_container():
    containers = _global_manager_patch()["spec"]["template"]["spec"]["containers"]
    assert containers[0]["name"] == "longhorn-global-manager"


def test_global_manager_patch_requests_the_defaults_value_and_no_limit():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    # Upstream ships the Deployment with no `resources`.
    resources = _container_resources(_global_manager_patch())
    _assert_request_only(resources)
    assert resources["requests"]["memory"] == str(
        LONGHORN_DEFAULT_VALUES["k3s_longhorn_global_manager_memory_request"]
    )


def test_global_manager_patch_holds_the_replicas_of_the_defaults_key():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    assert (
        _global_manager_patch()["spec"]["replicas"]
        == LONGHORN_DEFAULT_VALUES["k3s_longhorn_global_manager_replicas"]
    )


def _manager_max_unavailable(upstream: list[dict], patches: list[dict]):
    """The manager DaemonSet's `maxUnavailable` once every patch naming it is merged in.

    A strategic merge replaces a scalar under `updateStrategy.rollingUpdate`, so the last
    patch that sets the key wins, as kustomize applies them in the order the renderer lists.
    """
    (daemonset,) = [d for d in upstream if _target_of(d) == MANAGER_DAEMONSET]
    value = daemonset["spec"]["updateStrategy"]["rollingUpdate"]["maxUnavailable"]
    for patch in patches:
        if _target_of(patch) != MANAGER_DAEMONSET:
            continue
        rolling = (patch["spec"].get("updateStrategy") or {}).get("rollingUpdate") or {}
        value = rolling.get("maxUnavailable", value)
    return value


def _target_of(doc: dict) -> tuple:
    meta = doc.get("metadata") or {}
    return (doc.get("kind"), meta.get("name"), meta.get("namespace"))


def _docs(path) -> list[dict]:
    return [d for d in yaml_fast.safe_load_all(path.read_text()) if isinstance(d, dict)]


def test_the_manager_daemonset_rolls_one_pod_at_a_time():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    # The manager pods serve the admission webhook; upstream's `maxUnavailable: 100%` replaces both
    # at once, failing claim dry runs. One pod down at a time keeps the other serving.
    patches = [d for path in sorted(PATCHES.glob("*.y*ml")) for d in _docs(path)]
    assert _manager_max_unavailable(_docs(UPSTREAM), patches) == 1


def test_upstream_alone_replaces_every_manager_pod_at_once():
    # Upstream's own strategy, which the patch overrides; a refresh that changes it fails here and
    # the patch may be redundant.
    assert _manager_max_unavailable(_docs(UPSTREAM), []) == "100%"


CSI_SETTING = "system-managed-csi-components-resource-limits"


def _csi_setting_value() -> dict:
    """The parsed `value` of the CSI resource Setting in the `longhorn` role's render."""
    for role, _tpl, doc in rendered_docs():
        if (
            role == "longhorn"
            and doc.get("kind") == "Setting"
            and doc["metadata"]["name"] == CSI_SETTING
        ):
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


def test_no_vendored_longhorn_workload_runs_besteffort():
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    assert besteffort_workloads(LONGHORN_ROLE) == []


def _workload_container(
    path, kind: str, name: str, section: str, container: str
) -> dict:
    (doc,) = [
        d for d in _docs(path) if _target_of(d) == (kind, name, "longhorn-system")
    ]
    (found,) = [
        c
        for c in doc["spec"]["template"]["spec"].get(section) or []
        if c["name"] == container
    ]
    return found


@pytest.mark.parametrize(
    ("patch", "kind", "name", "section", "container", "key"),
    [
        (
            "longhorn-ui.yaml",
            "Deployment",
            "longhorn-ui",
            "containers",
            "longhorn-ui",
            "k3s_longhorn_ui_resources",
        ),
        (
            "longhorn-driver-deployer.yaml",
            "Deployment",
            "longhorn-driver-deployer",
            "containers",
            "longhorn-driver-deployer",
            "k3s_longhorn_driver_deployer_resources",
        ),
        (
            "longhorn-driver-deployer.yaml",
            "Deployment",
            "longhorn-driver-deployer",
            "initContainers",
            "wait-longhorn-manager",
            "k3s_longhorn_driver_deployer_wait_resources",
        ),
        (
            "longhorn-manager-pre-pull.yaml",
            "DaemonSet",
            "longhorn-manager",
            "containers",
            "pre-pull-share-manager-image",
            "k3s_longhorn_share_manager_pre_pull_resources",
        ),
    ],
)
def test_unsized_upstream_containers_get_the_defaults_requests_and_limits(
    patch, kind, name, section, container, key
):
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    # Upstream ships no `resources`, so the patch's block is what Flux applies; a refresh that adds
    # some fails the first assertion.
    assert "resources" not in _workload_container(
        UPSTREAM, kind, name, section, container
    )
    resources = _workload_container(PATCHES / patch, kind, name, section, container)[
        "resources"
    ]
    assert {
        f"{part}.{unit}" for part, values in resources.items() for unit in values
    } == {"requests.cpu", "requests.memory", "limits.cpu", "limits.memory"}
    assert resources == LONGHORN_DEFAULT_VALUES[key]
