"""One observability config edit must roll one observability workload.

Each workload carries its own trigger, and this module guards the ways that goes quiet:

  * **A ConfigMap edit rolls its own pod, through a `checksum/config` annotation.** Lose the
    annotation and the edit reaches the ConfigMap and never the pod, with the deploy fully
    green.
  * **The annotation hashes less than the ConfigMap.** The builder hashes ONE `data:` key's
    body for each workload, except grafana's, where it hashes both keys.
    A second key added to one of the other four lands outside the hash: the ConfigMap
    changes, the pod template does not, and the annotation is present throughout. That blinds
    the gate, so the key count is pinned below.
  * **The rule files are the one ConfigMap no annotation hashes.** Prometheus reloads them in
    place (`DECIDED: rules reload in place` in the role's builder), so a rule edit must not roll
    the pod. That holds only while Prometheus runs with `--config.auto-reload` and mounts the
    ConfigMap as a whole directory; without either, a rule edit reaches the ConfigMap and never
    the evaluation. `_rules_reload_problems` pins both in place of the key count.
"""

import copy

import pytest

from _k8s_render import pod_spec, pod_template, rendered_role_docs


_ROLE = "observability"

# A renamed template or moved role would leave every loop below iterating nothing.
_EXPECTED_WORKLOADS = frozenset(
    {
        "loki",
        "prometheus",
        "kube-state-metrics",
        "tempo",
        "otel-collector",
        "grafana",
        "alertmanager",
    }
)

# Adding a key to any but grafana-provisioning needs the builder's `_checksum` input widened in
# the same edit.
_CONFIGMAP_DATA_KEYS = {
    "prometheus-config": 1,
    "loki-config": 1,
    "tempo-config": 1,
    "otel-collector-config": 1,
    "grafana-provisioning": 2,
}

# One key per rule group, so its count moves with every rule PR.
_RULES_CONFIGMAP = "prometheus-rules"
_RULES_RELOAD_FLAG = "--config.auto-reload"
# One key per board, which Grafana's file provisioner re-reads, so it is exempt from the key count
# too.
_DASHBOARD_CONFIGMAPS = "grafana-dashboards-"

_WORKLOAD_KINDS = {"Deployment", "DaemonSet", "StatefulSet"}
_CHECKSUM_ANNOTATION = "checksum/config"


def _role_docs():
    return [doc for _role, _tpl, doc in rendered_role_docs(_ROLE) if doc]


def _names_of_kind(docs, kind):
    return {
        (doc.get("metadata") or {}).get("name")
        for doc in docs
        if doc.get("kind") == kind
    }


def _pod_annotations(workload):
    return (pod_template(workload).get("metadata") or {}).get("annotations") or {}


def _mounted_configmaps(workload):
    """ConfigMap names the workload's pod mounts as a volume."""
    names = {
        (volume.get("configMap") or {}).get("name")
        for volume in pod_spec(workload).get("volumes") or []
        if volume.get("configMap")
    }
    return {name for name in names if name}


def _workloads():
    docs = _role_docs()
    return {
        doc["metadata"]["name"]: doc
        for doc in docs
        if doc.get("kind") in _WORKLOAD_KINDS
    }


def test_the_census_finds_every_workload_the_role_renders():
    assert set(_workloads()) == _EXPECTED_WORKLOADS


def test_a_workload_mounting_a_role_configmap_carries_the_checksum_annotation():
    # fact: k8s/roles/observability/CLAUDE.md#One config change, one restart
    docs = _role_docs()
    own_configmaps = _names_of_kind(docs, "ConfigMap")
    assert own_configmaps, "observability renders no ConfigMap — the census is vacuous."

    checked = []
    for name, workload in sorted(_workloads().items()):
        mounted = _mounted_configmaps(workload) & own_configmaps
        if not mounted:
            continue
        checked.append(name)
        assert _CHECKSUM_ANNOTATION in _pod_annotations(workload), (
            f"{name} mounts {sorted(mounted)}, which this role renders, and its pod template "
            f"carries no {_CHECKSUM_ANNOTATION} annotation. A ConfigMap edit would reach the "
            "object and never the pod, with the deploy fully green."
        )
    assert set(checked) >= _EXPECTED_WORKLOADS - {
        "kube-state-metrics",
        "alertmanager",
    }, (
        f"only {sorted(checked)} were checked. kube-state-metrics renders no ConfigMap, and "
        "alertmanager reads its whole config from a Secret, so neither mounts a role "
        "ConfigMap; any other absence means the mount was not recognised."
    )


def test_no_role_configmap_grew_a_key_the_annotation_does_not_hash():
    # fact: k8s/roles/observability/CLAUDE.md#One config change, one restart
    counts = {
        (doc.get("metadata") or {}).get("name"): len(doc.get("data") or {})
        for doc in _role_docs()
        if doc.get("kind") == "ConfigMap"
        and (doc.get("metadata") or {}).get("name") != _RULES_CONFIGMAP
        and not str((doc.get("metadata") or {}).get("name")).startswith(
            _DASHBOARD_CONFIGMAPS
        )
    }
    assert counts == _CONFIGMAP_DATA_KEYS, (
        f"observability's ConfigMap data keys are {counts}, not {_CONFIGMAP_DATA_KEYS}. Each "
        "template hashes one `{% set %}` capture into its pod template; a key added outside "
        "that capture changes the ConfigMap without moving the pod template, so the edit "
        "reaches the object and never the pod. Widen the capture, then update this map."
    )


def _rules_reload_problems(workload):
    """Why `workload` would not reload a rule edit it mounts, or nothing when it would.

    A workload that mounts no `prometheus-rules` volume has nothing to reload.
    """
    spec = pod_spec(workload)
    volumes = {
        volume.get("name")
        for volume in spec.get("volumes") or []
        if (volume.get("configMap") or {}).get("name") == _RULES_CONFIGMAP
    }
    problems = []
    for container in spec.get("containers") or []:
        mounts = [
            m for m in container.get("volumeMounts") or [] if m.get("name") in volumes
        ]
        if not mounts:
            continue
        if _RULES_RELOAD_FLAG not in (container.get("args") or []):
            problems.append(
                f"{container.get('name')} mounts {_RULES_CONFIGMAP} without "
                f"{_RULES_RELOAD_FLAG}, and no annotation hashes that ConfigMap, so a rule "
                "edit never reaches the evaluation."
            )
        problems += [
            f"{container.get('name')} mounts {_RULES_CONFIGMAP} with subPath "
            f"{m['subPath']!r}, and a subPath mount never sees a ConfigMap update."
            for m in mounts
            if m.get("subPath")
        ]
    return problems


def test_prometheus_reloads_the_rules_it_mounts_is_clean():
    # fact: k8s/roles/observability/CLAUDE.md#One config change, one restart
    prometheus = _workloads()["prometheus"]
    # Non-vacuity: Prometheus mounts the rules, so the predicate has a subject.
    assert any(
        (volume.get("configMap") or {}).get("name") == _RULES_CONFIGMAP
        for volume in pod_spec(prometheus).get("volumes") or []
    ), f"prometheus no longer mounts {_RULES_CONFIGMAP}; this test has no subject."
    assert _rules_reload_problems(prometheus) == []


def _without(workload, *, flag=False, add_subpath=False):
    """A copy of `workload` with the reload flag dropped or a subPath added to the rules mount."""
    workload = copy.deepcopy(workload)
    for container in pod_spec(workload)["containers"]:
        if flag:
            container["args"] = [
                a for a in container["args"] if a != _RULES_RELOAD_FLAG
            ]
        if add_subpath:
            for mount in container["volumeMounts"]:
                if mount["name"] == _RULES_CONFIGMAP:
                    mount["subPath"] = "alerting-meta.yaml"
    return workload


def test_prometheus_mounting_the_rules_without_the_reload_flag_is_flagged():
    problems = _rules_reload_problems(_without(_workloads()["prometheus"], flag=True))
    assert len(problems) == 1 and _RULES_RELOAD_FLAG in problems[0], problems


def test_prometheus_mounting_the_rules_by_subpath_is_flagged():
    problems = _rules_reload_problems(
        _without(_workloads()["prometheus"], add_subpath=True)
    )
    assert len(problems) == 1 and "subPath" in problems[0], problems


@pytest.mark.parametrize(
    "volumes,expected",
    [
        ([{"name": "c", "configMap": {"name": "loki-config"}}], {"loki-config"}),
        ([{"name": "d", "emptyDir": {}}], set()),
    ],
)
def test_mounted_configmaps_reads_only_configmap_volumes(volumes, expected):
    assert (
        _mounted_configmaps({"spec": {"template": {"spec": {"volumes": volumes}}}})
        == expected
    )
