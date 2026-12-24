"""A REST-client Job's rendered RBAC grants every call its script makes.

The scripts here call the API server through a small `Kube` client rather than kubectl, so each
case subclasses that client to record `(method, path)` pairs, and `_script_rbac.rest_needs`
reads the needs from those. The kubectl-driven readers' cases are in
test_rbac_against_script.py, beside the derivation's own tests. Each case pins the plan's grant
set for its script, so a recorder that stopped recording cannot pass on an empty set.

Run: uv run pytest tests/k8s/rbac/test_rbac_against_rest_script.py
"""

import importlib
import json

from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from _script_rbac import grants, missing, rest_needs
from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from lib.tag_kinds import PRECHECK, VERIFY
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs


def _jellyfin_cap_calls(monkeypatch) -> list[tuple[str, str]]:
    """D5's jellyfin cap: the Job script's calls on an uncapped volume, its longest path.

    The replies hold the claim bound and the cap unset, so the script goes on from the reads
    to the patch and every call it can make is recorded.
    """
    monkeypatch.syspath_prepend(str(K8S_ROLES / "jellyfin" / "files"))
    script = importlib.import_module("jellyfin_snapshot_cap")
    calls = []

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method: str, path: str, body=None) -> tuple[int, dict]:
            calls.append((method, path))
            if path.endswith("/jellyfin-config"):
                return 200, {"spec": {"volumeName": "pvc-4f1c"}}
            return 200, {"spec": {"snapshotMaxSize": "0"}}

    env = {
        "CAP_NAMESPACE": "homelab",
        "CAP_CLAIM": "jellyfin-config",
        "CAP_MAX_SIZE": "17179869184",
    }
    assert script.main([], env, Recorder()) == 0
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


def test_the_jellyfin_cap_role_without_patch_is_flagged(monkeypatch, tmp_path) -> None:
    needs = rest_needs(_jellyfin_cap_calls(monkeypatch))
    docs = _jellyfin_cap_rbac(tmp_path)
    for doc in docs:
        for rule in doc.get("rules") or []:
            if rule["resources"] == ["volumes"]:
                rule["verbs"].remove("patch")
    assert missing(needs, grants(docs, "homelab", "jellyfin-snapshot-cap")) == [
        ("longhorn-system", "longhorn.io", "volumes", "patch", "pvc-4f1c")
    ]


def test_the_jellyfin_verify_account_holds_no_grant(tmp_path) -> None:
    """The verify Job reads no API; the cap's patch grant must not reach its account."""
    assert grants(_jellyfin_cap_rbac(tmp_path), "homelab", "jellyfin-verify") == []


def _pihole_guard_calls(monkeypatch) -> list[tuple[str, str]]:
    """D5's pihole sibling guard: its calls when instance 1 serves, its longest path.

    Instance 1's list answers with a ready endpoint, so the script goes on to read pihole-2's
    slices, and every call it can make is recorded.
    """
    monkeypatch.syspath_prepend(str(K8S_ROLES / "pihole" / "files"))
    script = importlib.import_module("pihole_sibling_guard")
    calls = []

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method: str, path: str, body=None) -> tuple[int, dict]:
            calls.append((method, path))
            ready = {"conditions": {"ready": True}}
            return 200, {"items": [{"endpoints": [ready]}]}

    env = {
        "GUARD_NAMESPACE": "homelab",
        "GUARD_INSTANCE_SERVICE": "pihole",
        "GUARD_SIBLING_SERVICE": "pihole-2-web",
        "GUARD_WAIT_SECONDS": "300",
    }
    assert script.main([], env, Recorder()) == 0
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


def test_the_pihole_guard_role_without_list_is_flagged(monkeypatch) -> None:
    needs = rest_needs(_pihole_guard_calls(monkeypatch))
    docs = _pihole_guard_rbac()
    for doc in docs:
        for rule in doc.get("rules") or []:
            rule["verbs"].remove("list")
    assert missing(needs, grants(docs, "homelab", "pihole-sibling-guard")) == [
        ("homelab", "discovery.k8s.io", "endpointslices", "list", None)
    ]


def _home_ips_calls(monkeypatch) -> list[tuple[str, str]]:
    """H2.4c: the crowdsec-home-ips CronJob's calls on a good lookup, its one write."""
    monkeypatch.syspath_prepend(str(K8S_ROLES / "crowdsec" / "files"))
    script = importlib.import_module("home_ips_discover")
    calls = []

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method: str, path: str, body=None) -> tuple[int, dict]:
            calls.append((method, path))
            return 200, {}

    env = {"HOME_IPS_NAMESPACE": "homelab", "HOME_IPS_CONFIGMAP": "crowdsec-home-ips"}
    assert (
        script.main(
            [],
            env,
            Recorder(),
            opener=lambda *a, **k: (_ for _ in ()).throw(OSError("offline")),
            read_if_inet6=lambda: "",
        )
        == 0
    )
    return calls


def _home_ips_rbac() -> list[dict]:
    return as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("crowdsec", "home-ips-rbac.yaml")
            )
        ),
        "crowdsec home-ips-rbac.yaml",
    )


def test_the_home_ips_role_grants_every_call_its_script_makes(monkeypatch) -> None:
    needs = rest_needs(_home_ips_calls(monkeypatch))
    # The merge patch never needs `get`.
    assert needs == {("homelab", "", "configmaps", "patch", "crowdsec-home-ips")}
    granted = grants(_home_ips_rbac(), "homelab", "crowdsec-home-ips")
    assert missing(needs, granted) == []


def test_the_home_ips_role_without_patch_is_flagged(monkeypatch) -> None:
    needs = rest_needs(_home_ips_calls(monkeypatch))
    docs = _home_ips_rbac()
    for doc in docs:
        for rule in doc.get("rules") or []:
            rule["verbs"] = ["get"]
    assert missing(needs, grants(docs, "homelab", "crowdsec-home-ips")) == [
        ("homelab", "", "configmaps", "patch", "crowdsec-home-ips")
    ]


def _reconcile_calls(monkeypatch, tmp_path) -> list[tuple[str, str]]:
    """H1.6: the longhorn-reconcile CronJob's calls on a run that has every write to make.

    One volume sits in a group it must leave, so the run lists both collections and patches the
    volume. It makes no Deployment call: the CSI request is a Longhorn Setting.
    """
    monkeypatch.syspath_prepend(str(K8S_ROLES / "longhorn-reconcile" / "files"))
    script = importlib.import_module("longhorn_reconcile")
    calls = []
    volume = {
        "metadata": {
            "name": "pvc-1",
            "labels": {"recurring-job-group.longhorn.io/default": "enabled"},
        },
        "status": {
            "kubernetesStatus": {"namespace": "homelab", "pvcName": "crowdsec-db"}
        },
    }

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method, path, body=None):
            calls.append((method, path))
            if path.endswith("/volumes"):
                return 200, {"items": [volume]}
            if path == "/api/v1/persistentvolumeclaims":
                return 200, {"items": []}
            return 200, {}

    tiers = tmp_path / "tiers.json"
    tiers.write_text(
        json.dumps({"r2": [], "weekly": {}, "nobackup": ["homelab/crowdsec-db"]})
    )
    env = {
        "RECONCILE_NAMESPACE": "longhorn-system",
        "RECONCILE_TIERS_FILE": str(tiers),
    }
    assert script.main([], env, Recorder()) == 0
    assert [m for m, _ in calls].count("PATCH") == 1
    return calls


def _reconcile_rbac() -> list[dict]:
    return as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("longhorn-reconcile", "rbac.yaml")
            )
        ),
        "longhorn-reconcile rbac.yaml",
    )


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
    granted = grants(_reconcile_rbac(), "longhorn-system", "longhorn-reconcile")
    assert missing(needs, granted) == []


def test_the_longhorn_reconcile_role_without_the_pvc_list_is_flagged(
    monkeypatch, tmp_path
) -> None:
    needs = rest_needs(_reconcile_calls(monkeypatch, tmp_path))
    docs = [d for d in _reconcile_rbac() if "ClusterRole" not in d["kind"]]
    assert missing(needs, grants(docs, "longhorn-system", "longhorn-reconcile")) == [
        (None, "", "persistentvolumeclaims", "list", None)
    ]


def _reaper_calls(monkeypatch, env: dict[str, str]) -> list[tuple[str, str]]:
    """A reaper CronJob's calls on a run that finds one pod to delete per namespace.

    The tombstone is served in every namespace, and the failed Job pod beside it outside homelab.
    """
    monkeypatch.syspath_prepend(str(K8S_ROLES / "failed-pod-reaper" / "files"))
    script = importlib.import_module("failed_pod_reaper")
    calls = []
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

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method: str, path: str, body=None) -> tuple[int, dict]:
            calls.append((method, path))
            namespace = path.split("/")[4]
            pods = [tombstone] if namespace == "homelab" else [tombstone, job_pod]
            return 200, {"items": pods}

    assert script.main([], env, Recorder()) == 0
    return calls


def _cronjob_env(name: str) -> dict[str, str]:
    """The env the rendered CronJob `name` gives the script."""
    docs: list[dict] = [
        as_object(d, "failed-pod-reaper cronjob.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("failed-pod-reaper", "cronjob.yaml")
        )
        if d
    ]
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


def _reaper_rbac() -> list[dict]:
    return as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("failed-pod-reaper", "rbac.yaml")
            )
        ),
        "failed-pod-reaper rbac.yaml",
    )


def test_the_failed_pod_reaper_role_grants_every_call_its_script_makes(
    monkeypatch,
) -> None:
    env = _cronjob_env("failed-pod-reaper")
    needs = rest_needs(_reaper_calls(monkeypatch, env))
    assert needs == {
        ("homelab", "", "pods", "list", None),
        ("homelab", "", "pods", "delete", "tdarr-1"),
    }
    granted = grants(_reaper_rbac(), "homelab", "failed-pod-reaper")
    assert missing(needs, granted) == []


def test_the_failed_pod_reaper_role_without_delete_is_flagged(monkeypatch) -> None:
    needs = rest_needs(_reaper_calls(monkeypatch, _cronjob_env("failed-pod-reaper")))
    docs = _reaper_rbac()
    for doc in docs:
        for rule in doc.get("rules") or []:
            rule["verbs"] = ["list"]
    assert missing(needs, grants(docs, "homelab", "failed-pod-reaper")) == [
        ("homelab", "", "pods", "delete", "tdarr-1"),
    ]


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
    granted = grants(_reaper_rbac(), "kube-system", "failed-pod-reaper-addons")
    assert missing(needs, granted) == []


def test_the_workload_namespace_reaper_holds_no_grant_outside_homelab() -> None:
    """The add-on grant reaches every pod in two system namespaces, so a pod that runs as
    the homelab account must not reach it."""
    scopes = {g[0] for g in grants(_reaper_rbac(), "homelab", "failed-pod-reaper")}
    assert scopes == {"homelab"}


def _zot_tagger_calls(monkeypatch) -> list[tuple[str, str]]:
    """The keep-set tagger's API calls on a run that reads one workload list each."""
    monkeypatch.syspath_prepend(str(K8S_ROLES / "zot" / "files"))
    script = importlib.import_module("zot_tagger")
    calls = []

    class Recorder(script.Http):
        def __init__(self):
            super().__init__("https://api", {}, 1)

        def call(self, method, path, body=None, headers=None, timeout=None):
            calls.append((method, path))
            return 200, {}, b'{"items": []}'

    env = {
        "ZOT_UPSTREAMS": '{"ghcr.io": "ghcr"}',
        "ZOT_PLATFORM": "linux/amd64",
        "ZOT_NEW_PER_RUN": "1",
    }
    script.main([], env, Recorder(), script.Zot(Recorder()))
    return [call for call in calls if not call[1].startswith("/v2/")]


def _zot_tagger_rbac() -> list[dict]:
    return as_object_list(
        list(yaml_fast.safe_load_all(render_role_template("zot", "tagger-rbac.yaml"))),
        "zot tagger-rbac.yaml",
    )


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
    assert missing(needs, grants(_zot_tagger_rbac(), "homelab", "zot-tagger")) == []


def test_the_zot_tagger_role_without_jobs_is_flagged(monkeypatch) -> None:
    needs = rest_needs(_zot_tagger_calls(monkeypatch))
    docs = _zot_tagger_rbac()
    for doc in docs:
        for rule in doc.get("rules") or []:
            if rule["resources"] == ["cronjobs", "jobs"]:
                rule["resources"] = ["cronjobs"]
    assert missing(needs, grants(docs, "homelab", "zot-tagger")) == [
        (None, "batch", "jobs", "list", None)
    ]
