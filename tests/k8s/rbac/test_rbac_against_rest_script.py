"""A REST-client Job's rendered RBAC grants every call its script makes.

The scripts here call the API server through a small `Kube` client rather than kubectl, so each
case records that client's `(method, path)` pairs with `_script_rbac.recorder`, and `_script_rbac.rest_needs`
reads the needs from those. The kubectl-driven readers' cases are in
test_rbac_against_script.py, beside the derivation's own tests. Each case pins the plan's grant
set for its script, so a recorder that stopped recording cannot pass on an empty set.

Run: uv run pytest tests/k8s/rbac/test_rbac_against_rest_script.py
"""

import json

from _script_rbac import (
    grants,
    missing,
    recorder,
    rest_needs,
    role_docs,
    role_script,
)
from lib import yaml_fast
from lib.json_types import as_object_list
from lib.tag_kinds import PRECHECK, VERIFY
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs


def _jellyfin_cap_calls(monkeypatch) -> list[tuple[str, str]]:
    """D5's jellyfin cap: the Job script's calls on an uncapped volume, its longest path.

    The replies hold the claim bound and the cap unset, so the script goes on from the reads
    to the patch and every call it can make is recorded.
    """
    script = role_script(monkeypatch, "jellyfin", "jellyfin_snapshot_cap")

    def reply(_method: str, path: str) -> tuple[int, dict]:
        if path.endswith("/jellyfin-config"):
            return 200, {"spec": {"volumeName": "pvc-4f1c"}}
        return 200, {"spec": {"snapshotMaxSize": "0"}}

    kube, calls = recorder(script.Kube, reply)

    env = {
        "CAP_NAMESPACE": "homelab",
        "CAP_CLAIM": "jellyfin-config",
        "CAP_MAX_SIZE": "17179869184",
    }
    assert script.main([], env, kube) == 0
    assert [method for method, _ in calls] == ["GET", "GET", "PATCH"]
    return calls


def _jellyfin_cap_rbac(tmp_path) -> list[dict]:
    stubs = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(stubs)]) == 0
    text = cluster.render_tag("jellyfin", load_stubs(stubs)).kinds[VERIFY]["rbac.yaml"]
    return as_object_list(list(yaml_fast.safe_load_all(text)), "jellyfin rbac.yaml")


def test_the_jellyfin_cap_role_grants_every_call_its_script_makes(
    monkeypatch, tmp_path
) -> None:
    needs = rest_needs(_jellyfin_cap_calls(monkeypatch))
    # The plan's grant set for the cap (*jellyfin's cap*).
    assert needs == {
        ("homelab", "", "persistentvolumeclaims", "get", "jellyfin-config"),
        ("longhorn-system", "longhorn.io", "volumes", "get", "pvc-4f1c"),
        ("longhorn-system", "longhorn.io", "volumes", "patch", "pvc-4f1c"),
    }
    granted = grants(_jellyfin_cap_rbac(tmp_path), "homelab", "jellyfin-snapshot-cap")
    assert missing(needs, granted) == []


def _pihole_guard_calls(monkeypatch) -> list[tuple[str, str]]:
    """D5's pihole sibling guard: its calls when instance 1 serves, its longest path.

    Instance 1's list answers with a ready endpoint, so the script goes on to read pihole-2's
    slices, and every call it can make is recorded.
    """
    script = role_script(monkeypatch, "pihole", "pihole_sibling_guard")

    slices = {"items": [{"endpoints": [{"conditions": {"ready": True}}]}]}
    kube, calls = recorder(script.Kube, lambda *_: (200, slices))

    env = {
        "GUARD_NAMESPACE": "homelab",
        "GUARD_INSTANCE_SERVICE": "pihole",
        "GUARD_SIBLING_SERVICE": "pihole-2-web",
        "GUARD_WAIT_SECONDS": "300",
    }
    assert script.main([], env, kube) == 0
    assert len(calls) == 2
    return calls


def _pihole_guard_rbac() -> list[dict]:
    text = cluster.render_tag("pihole", shadow_diff.stub_vars()).kinds[PRECHECK][
        "rbac.yaml"
    ]
    return as_object_list(list(yaml_fast.safe_load_all(text)), "pihole rbac.yaml")


def test_the_pihole_guard_role_grants_every_call_its_script_makes(monkeypatch) -> None:
    needs = rest_needs(_pihole_guard_calls(monkeypatch))
    assert needs == {("homelab", "discovery.k8s.io", "endpointslices", "list", None)}
    granted = grants(_pihole_guard_rbac(), "homelab", "pihole-sibling-guard")
    assert missing(needs, granted) == []


def _home_ips_calls(monkeypatch) -> list[tuple[str, str]]:
    """H2.4c: the crowdsec-home-ips CronJob's calls on a good lookup, its one write."""
    script = role_script(monkeypatch, "crowdsec", "home_ips_discover")

    kube, calls = recorder(script.Kube, lambda *_: (200, {}))

    env = {"HOME_IPS_NAMESPACE": "homelab", "HOME_IPS_CONFIGMAP": "crowdsec-home-ips"}
    assert (
        script.main(
            [],
            env,
            kube,
            opener=lambda *a, **k: (_ for _ in ()).throw(OSError("offline")),
            read_if_inet6=lambda: "",
        )
        == 0
    )
    return calls


def test_the_home_ips_role_grants_every_call_its_script_makes(monkeypatch) -> None:
    needs = rest_needs(_home_ips_calls(monkeypatch))
    # The merge patch never needs `get`.
    assert needs == {("homelab", "", "configmaps", "patch", "crowdsec-home-ips")}
    granted = grants(
        role_docs("crowdsec", "home-ips-rbac.yaml"), "homelab", "crowdsec-home-ips"
    )
    assert missing(needs, granted) == []


def _reconcile_calls(monkeypatch, tmp_path) -> list[tuple[str, str]]:
    """H1.6: the longhorn-reconcile CronJob's calls on a run that has every write to make.

    One volume sits in a group it must leave, so the run lists both collections and patches the
    volume. It makes no Deployment call: the CSI request is a Longhorn Setting.
    """
    script = role_script(monkeypatch, "longhorn-reconcile", "longhorn_reconcile")
    volume = {
        "metadata": {
            "name": "pvc-1",
            "labels": {"recurring-job-group.longhorn.io/default": "enabled"},
        },
        "status": {
            "kubernetesStatus": {"namespace": "homelab", "pvcName": "crowdsec-db"}
        },
    }

    def reply(_method: str, path: str) -> tuple[int, dict]:
        if path.endswith("/volumes"):
            return 200, {"items": [volume]}
        if path == "/api/v1/persistentvolumeclaims":
            return 200, {"items": []}
        return 200, {}

    kube, calls = recorder(script.Kube, reply)

    tiers = tmp_path / "tiers.json"
    tiers.write_text(
        json.dumps({"r2": [], "weekly": {}, "nobackup": ["homelab/crowdsec-db"]})
    )
    env = {
        "RECONCILE_NAMESPACE": "longhorn-system",
        "RECONCILE_TIERS_FILE": str(tiers),
    }
    assert script.main([], env, kube) == 0
    assert [m for m, _ in calls].count("PATCH") == 1
    return calls


def test_the_longhorn_reconcile_role_grants_every_call_its_script_makes(
    monkeypatch, tmp_path
) -> None:
    # fact: k8s/roles/longhorn-reconcile/CLAUDE.md#Report-only first; RBAC stays at list and patch; a volume on two lists or in no group is never guessed at
    needs = rest_needs(_reconcile_calls(monkeypatch, tmp_path))
    # The script lists once and never reads one volume.
    assert needs == {
        ("longhorn-system", "longhorn.io", "volumes", "list", None),
        ("longhorn-system", "longhorn.io", "volumes", "patch", "pvc-1"),
        (None, "", "persistentvolumeclaims", "list", None),
    }
    granted = grants(
        role_docs("longhorn-reconcile", "rbac.yaml"),
        "longhorn-system",
        "longhorn-reconcile",
    )
    assert missing(needs, granted) == []


def _reaper_calls(monkeypatch, env: dict[str, str]) -> list[tuple[str, str]]:
    """A reaper CronJob's calls on a run that finds one pod to delete per namespace.

    The tombstone is served in every namespace, and the failed Job pod beside it outside homelab.
    """
    script = role_script(monkeypatch, "failed-pod-reaper", "failed_pod_reaper")
    tombstone = {
        "metadata": {
            "name": "tdarr-1",
            "uid": "u",
            "ownerReferences": [{"kind": "ReplicaSet"}],
        },
        "status": {"phase": "Failed", "reason": "UnexpectedAdmissionError"},
    }
    job_pod = {
        "metadata": {
            "name": "helm-install-1",
            "uid": "j",
            "ownerReferences": [{"kind": "Job"}],
        },
        "status": {"phase": "Failed"},
    }

    def reply(_method: str, path: str) -> tuple[int, dict]:
        homelab = path.split("/")[4] == "homelab"
        return 200, {"items": [tombstone] if homelab else [tombstone, job_pod]}

    kube, calls = recorder(script.Kube, reply)

    assert script.main([], env, kube) == 0
    return calls


def _cronjob_env(name: str) -> dict[str, str]:
    """The env the rendered CronJob `name` gives the script."""
    docs = role_docs("failed-pod-reaper", "cronjob.yaml")
    [cronjob] = [
        d for d in docs if d.get("kind") == "CronJob" and d["metadata"]["name"] == name
    ]
    [container] = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ]
    return {
        e["name"]: e["value"]
        for e in container["env"]
        if e["name"].startswith("REAPER_")
    }


def test_the_failed_pod_reaper_role_grants_every_call_its_script_makes(
    monkeypatch,
) -> None:
    env = _cronjob_env("failed-pod-reaper")
    needs = rest_needs(_reaper_calls(monkeypatch, env))
    assert needs == {
        ("homelab", "", "pods", "list", None),
        ("homelab", "", "pods", "delete", "tdarr-1"),
    }
    granted = grants(
        role_docs("failed-pod-reaper", "rbac.yaml"), "homelab", "failed-pod-reaper"
    )
    assert missing(needs, granted) == []


def test_the_addons_reaper_roles_grant_every_call_its_script_makes(
    monkeypatch,
) -> None:
    """The kube-system CronJob's calls, against its own account's grants."""
    env = _cronjob_env("failed-pod-reaper-addons")
    needs = rest_needs(_reaper_calls(monkeypatch, env))
    job_namespaces = env["REAPER_JOB_NAMESPACES"].split()
    namespaces = job_namespaces + env["REAPER_NAMESPACES"].split()
    assert {"kube-system", "longhorn-system", "observability"} <= set(namespaces)
    assert needs == {
        (namespace, "", "pods", verb, name)
        for namespace in namespaces
        for verb, name in (("list", None), ("delete", "tdarr-1"))
    } | {
        (namespace, "", "pods", "delete", "helm-install-1")
        for namespace in job_namespaces
    }
    granted = grants(
        role_docs("failed-pod-reaper", "rbac.yaml"),
        "kube-system",
        "failed-pod-reaper-addons",
    )
    assert missing(needs, granted) == []


def test_the_workload_namespace_reaper_holds_no_grant_outside_homelab() -> None:
    """The add-on grant reaches every pod in two system namespaces, so a pod that runs as
    the homelab account must not reach it."""
    scopes = {
        g[0]
        for g in grants(
            role_docs("failed-pod-reaper", "rbac.yaml"), "homelab", "failed-pod-reaper"
        )
    }
    assert scopes == {"homelab"}


def _zot_tagger_calls(monkeypatch) -> list[tuple[str, str]]:
    """The keep-set tagger's API calls on a run that reads one workload list each."""
    script = role_script(monkeypatch, "zot", "zot_tagger")

    http, calls = recorder(
        script.Http, lambda *_: (200, {}, b'{"items": []}'), "https://api", {}, 1
    )
    env = {
        "ZOT_UPSTREAMS": '{"ghcr.io": "ghcr"}',
        "ZOT_PLATFORM": "linux/amd64",
        "ZOT_NEW_PER_RUN": "1",
    }
    script.main([], env, http, script.Zot(http))
    return [call for call in calls if not call[1].startswith("/v2/")]


def test_the_zot_tagger_role_grants_every_call_its_script_makes(monkeypatch) -> None:
    # fact: k8s/roles/zot/CLAUDE.md#What the tagger writes (the autonomous-role contract)
    needs = rest_needs(_zot_tagger_calls(monkeypatch))
    assert needs == {
        (None, group, resource, "list", None)
        for group, resource in (
            ("", "pods"),
            ("apps", "deployments"),
            ("apps", "statefulsets"),
            ("apps", "daemonsets"),
            ("batch", "cronjobs"),
            ("batch", "jobs"),
            ("source.toolkit.fluxcd.io", "ocirepositories"),
            ("kustomize.toolkit.fluxcd.io", "kustomizations"),
        )
    }
    assert (
        missing(
            needs, grants(role_docs("zot", "tagger-rbac.yaml"), "homelab", "zot-tagger")
        )
        == []
    )
