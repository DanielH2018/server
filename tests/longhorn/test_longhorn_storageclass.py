"""The Longhorn StorageClass never pins a replica count, and each routed volume is a real PVC.

A StorageClass parameter beats the `default-replica-count` Setting, and upstream's class hardcodes
`numberOfReplicas: "3"`. On fewer than three nodes every volume then asks for replicas it can never
schedule and stays Degraded, which hides a real fault. The `longhorn` role patches the class in
(files/patches/longhorn-storageclass.yaml, H1.5a) without that parameter.

Run: uv run pytest tests/longhorn/test_longhorn_storageclass.py
"""

from lib import yaml_fast
from lib.json_types import as_object
from lib.service_tiers import resolved_tier_lists

from _k8s_render import rendered_docs

from _helpers import load_defaults
from lib.repo_paths import K8S_ROLES, LONGHORN_RECONCILE_ROLE

LONGHORN_ROLE = K8S_ROLES / "longhorn"
CLASS_PATCH = LONGHORN_ROLE / "files" / "patches" / "longhorn-storageclass.yaml"
UPSTREAM = LONGHORN_ROLE / "files" / "upstream" / "longhorn.yaml"
CLASS_KEY = "storageclass.yaml"


def _class_in(configmap: dict) -> dict:
    """The StorageClass a `longhorn-storageclass` ConfigMap carries under its one key."""
    return as_object(yaml_fast.safe_load(configmap["data"][CLASS_KEY]), CLASS_KEY)


def _patched_configmap() -> dict:
    return as_object(
        yaml_fast.safe_load(CLASS_PATCH.read_text()), "longhorn-storageclass.yaml"
    )


def _upstream_configmap() -> dict:
    docs: list[dict] = [
        d for d in yaml_fast.safe_load_all(UPSTREAM.read_text()) if isinstance(d, dict)
    ]
    for doc in docs:
        if (
            doc["kind"] == "ConfigMap"
            and doc["metadata"]["name"] == "longhorn-storageclass"
        ):
            return doc
    raise AssertionError("longhorn.yaml declares no ConfigMap longhorn-storageclass")


def _drift_from_upstream(upstream: dict, ours: dict) -> list[str]:
    """Each top-level key where `ours` differs from `upstream` beyond `numberOfReplicas`."""
    expected = {
        **upstream,
        "parameters": {
            k: v
            for k, v in upstream.get("parameters", {}).items()
            if k != "numberOfReplicas"
        },
    }
    return [
        key
        for key in sorted(set(expected) | set(ours))
        if expected.get(key) != ours.get(key)
    ]


def test_the_class_differs_from_upstreams_only_by_the_replica_count():
    # A release that adds a parameter fails here until the patch carries it.
    # fact: k8s/roles/longhorn/CLAUDE.md#Each patch equals its defaults key; a class with a secret parameter needs two patches removed first
    drift = _drift_from_upstream(
        _class_in(_upstream_configmap()), _class_in(_patched_configmap())
    )
    assert drift == [], (
        f"the patched class differs from the vendored upstream class in {drift}. Re-sync "
        "files/patches/longhorn-storageclass.yaml from longhorn.yaml, minus numberOfReplicas"
    )


def test_a_class_that_drops_a_parameter_or_keeps_the_replica_count_is_flagged():
    upstream = _class_in(_upstream_configmap())
    ours = _class_in(_patched_configmap())
    assert "numberOfReplicas" in upstream["parameters"]
    assert _drift_from_upstream(upstream, ours) == []
    dropped = {**ours, "parameters": {**ours["parameters"]}}
    del dropped["parameters"]["backupTargetName"]
    assert _drift_from_upstream(upstream, dropped) == ["parameters"]
    pinned = {**ours, "parameters": {**ours["parameters"], "numberOfReplicas": "3"}}
    assert _drift_from_upstream(upstream, pinned) == ["parameters"]


_ROUTING_LISTS = (
    "k3s_longhorn_r2_volumes",
    "k3s_longhorn_weekly_volumes",
    "k3s_longhorn_nobackup_volumes",
)


def _declared_pvcs() -> set[str]:
    """Every `namespace/name` a k8s role renders a PersistentVolumeClaim for."""
    return {
        f"{doc['metadata'].get('namespace', 'homelab')}/{doc['metadata']['name']}"
        for _role, _tpl, doc in rendered_docs()
        if doc.get("kind") == "PersistentVolumeClaim"
        and doc.get("metadata", {}).get("name")
    }


# Named so a render that stops producing claims fails by name.
_KNOWN_DECLARED_PVCS = frozenset(
    {
        "homelab/pihole-etc",
        "homelab/traefik-acme",
        "observability/grafana-data",
    }
)


def test_backup_routing_lists_are_pairwise_disjoint():
    defaults = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))
    lists = {name: set(defaults.get(name) or []) for name in _ROUTING_LISTS}
    overlaps = []
    for i, left in enumerate(_ROUTING_LISTS):
        for right in _ROUTING_LISTS[i + 1 :]:
            shared = lists[left] & lists[right]
            if shared:
                overlaps.append(f"{left} ∩ {right} = {sorted(shared)}")
    assert not overlaps, (
        "a volume in two routing lists has an ambiguous backup destination: "
        + "; ".join(overlaps)
    )


def test_every_routed_volume_is_a_real_pvc():
    # A typo here fails nothing at deploy: the label reconcile matches no volume and leaves the PVC
    # on its previous tier.
    defaults = resolved_tier_lists(load_defaults(LONGHORN_RECONCILE_ROLE))
    declared = _declared_pvcs()
    missing = _KNOWN_DECLARED_PVCS - declared
    assert not missing, f"the render no longer holds {sorted(missing)}"
    unknown = {
        f"{name}: {entry}"
        for name in _ROUTING_LISTS
        for entry in (defaults.get(name) or [])
        if entry not in declared
    }
    assert not unknown, (
        "these routing entries name no PVC declared by any k8s role, so they route "
        f"nothing: {sorted(unknown)}"
    )
