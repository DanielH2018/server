"""The flux role's vendored install: its header, its digests, its fence and its controllers.

`k8s/roles/flux/files/gotk-components.yaml` is generated, never edited, and
the role's builder fits it to the fleet guards through `flux_components`. Each property here is one the fleet guards cannot see:

- the header names the `flux_version` the file was generated at, so a Renovate bump of the
  version alone fails here rather than deploying the old release under a new name;
- every controller image is pinned by digest, which the fleet digest rule reads from `*_image`
  defaults only;
- no NetworkPolicy in `flux-system` admits every namespace, which the two dropped upstream
  policies did;
- kustomize-controller's `--concurrent` equals `k8s_rollout_batch_width` plus the soak's one
  worker, and the width alone is the figure `chained_timeout.py` derives `verify`'s queueing
  term from;
- source-controller's `TUF_ROOT` sits on a memory-backed volume, so an unclean reboot cannot
  leave a truncated Sigstore cache that fails every signature check, and its legacy TUF
  client keeps no cache on disk at all.

The sync objects' properties are in test_flux_sync.py.
"""

import re

from deploy_tools import chained_timeout
import pytest
from lib.estate import shared_vars
from renderer.template_filters.flux_components import flux_components

from _helpers import load_defaults, K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object_list
from _k8s_render import rendered_role_docs

FLUX = K8S_ROLES / "flux"
VENDORED = FLUX / "files" / "gotk-components.yaml"
CONTROLLERS = frozenset(
    {"source-controller", "kustomize-controller", "notification-controller"}
)
_DIGEST_PINNED = re.compile(r"^[^@\s]+:[^@\s]+@sha256:[0-9a-f]{64}$")


def _flux_docs() -> list[dict]:
    return [doc for _role, _tpl, doc in rendered_role_docs("flux")]


def _pod(docs: list[dict], deployment: str) -> dict:
    return next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment
    )["spec"]["template"]["spec"]


def _flux_version() -> str:
    return load_defaults(FLUX)["flux_version"]


def header_names_version(text: str, version: str) -> bool:
    """Whether the vendored file was generated at `version`, by every mark it carries.

    Line 1, the pipeline, is hand-copied, so a bump that edited it and skipped the regeneration
    would still match it. `flux install` itself writes `# Flux Version: <v>` and stamps
    `app.kubernetes.io/version: <v>` on every object, so those must name `version` too.
    """
    first = text.split("\n", 1)[0]
    stamped = set(re.findall(r"^\s+app\.kubernetes\.io/version: (\S+)$", text, re.M))
    return (
        first.startswith("# flux install --export ")
        and f" --version={version} " in first
        and re.findall(r"^# Flux Version: (\S+)$", text, re.M) == [version]
        and stamped == {version}
    )


def test_header_names_version_is_clean_on_the_vendored_file():
    assert header_names_version(VENDORED.read_text(), _flux_version())


def test_header_names_version_is_flagged_on_a_hand_edited_pipeline_line():
    """The red half the pipeline line alone misses: line 1 says the new release, and the body
    flux generated still says the old one."""
    version = _flux_version()
    first, body = VENDORED.read_text().split("\n", 1)
    edited = first.replace(f"--version={version}", "--version=v99.0.0") + "\n" + body
    assert " --version=v99.0.0 " in edited.split("\n", 1)[0]
    assert not header_names_version(edited, "v99.0.0")


def unpinned_images(docs: list[dict]) -> dict[str, list[str]]:
    """{Deployment name: [image]} for each container image not pinned as `<repo>:<tag>@<digest>`."""
    found = {}
    for doc in docs:
        if doc.get("kind") != "Deployment":
            continue
        pod = doc["spec"]["template"]["spec"]
        images = [c["image"] for c in pod.get("initContainers", []) + pod["containers"]]
        found[doc["metadata"]["name"]] = [
            i for i in images if not _DIGEST_PINNED.match(i)
        ]
    return found


def test_unpinned_images_is_clean_on_every_flux_controller():
    found = unpinned_images(_flux_docs())
    assert set(found) == CONTROLLERS, f"the census found {sorted(found)}"
    assert not any(found.values()), found


def test_unpinned_images_is_flagged_on_a_tag_only_image():
    docs = _flux_docs()
    container = _pod(docs, "kustomize-controller")["containers"][0]
    container["image"] = container["image"].split("@", 1)[0]
    assert unpinned_images(docs)["kustomize-controller"] == [container["image"]]


def all_namespace_peers(docs: list[dict], namespace: str) -> list[str]:
    """Names of the NetworkPolicies in `namespace` with a peer that matches every namespace.

    An empty `namespaceSelector` selects every namespace, whatever pod selector sits beside it.
    """
    found = []
    for doc in docs:
        if doc.get("kind") != "NetworkPolicy":
            continue
        if doc["metadata"].get("namespace") != namespace:
            continue
        for rule in doc["spec"].get("ingress") or []:
            for peer in rule.get("from") or []:
                selector = peer.get("namespaceSelector")
                if selector is not None and not (
                    selector.get("matchLabels") or selector.get("matchExpressions")
                ):
                    found.append(doc["metadata"]["name"])
    return found


_UPSTREAM_DROPPED = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: allow-scraping, namespace: flux-system}
spec:
  ingress:
  - from:
    - namespaceSelector: {}
    ports: [{port: 8080, protocol: TCP}]
  podSelector: {}
  policyTypes: [Ingress]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: allow-webhooks, namespace: flux-system}
spec:
  ingress:
  - from:
    - namespaceSelector: {}
    ports: [{port: 9292, protocol: TCP}]
  podSelector: {matchLabels: {app: notification-controller}}
  policyTypes: [Ingress]
"""


def test_all_namespace_peers_is_clean_on_the_rendered_fence():
    # fact: k8s/roles/flux/CLAUDE.md#The `flux-system` fence
    docs = _flux_docs()
    policies = {d["metadata"]["name"] for d in docs if d["kind"] == "NetworkPolicy"}
    assert {"allow-egress", "flux-allow-prometheus"} <= policies, policies
    assert all_namespace_peers(docs, "flux-system") == []


def test_all_namespace_peers_is_flagged_on_the_unfiltered_install():
    docs: list[dict] = _flux_docs() + as_object_list(
        list(yaml_fast.safe_load_all(_UPSTREAM_DROPPED)), "upstream install"
    )
    assert all_namespace_peers(docs, "flux-system") == [
        "allow-scraping",
        "allow-webhooks",
    ]


def cluster_wide_accounts(docs: list[dict]) -> dict[str, set[str]]:
    """Each ClusterRoleBinding's name mapped to the accounts it names."""
    return {
        doc["metadata"]["name"]: {s["name"] for s in doc["subjects"]}
        for doc in docs
        if doc["kind"] == "ClusterRoleBinding"
    }


def test_the_notification_controller_holds_rights_in_its_own_namespace_alone():
    # fact: k8s/roles/flux/CLAUDE.md#How the render meets the fleet guards
    docs = _flux_docs()
    assert cluster_wide_accounts(docs) == {
        "cluster-reconciler-flux-system": {"kustomize-controller"},
        "crd-controller-flux-system": {"kustomize-controller", "source-controller"},
    }
    [binding] = [d for d in docs if d["kind"] == "RoleBinding"]
    assert [(s["namespace"], s["name"]) for s in binding["subjects"]] == [
        ("flux-system", "notification-controller")
    ]
    args = _pod(docs, "notification-controller")["containers"][0]["args"]
    assert "--watch-all-namespaces=false" in args


def test_upstreams_install_binds_the_notification_controller_cluster_wide():
    docs = as_object_list(
        list(yaml_fast.safe_load_all(VENDORED.read_text())), "vendored install"
    )
    bound = cluster_wide_accounts(docs)["crd-controller-flux-system"]
    assert "notification-controller" in bound


_DEPLOYMENT = """
apiVersion: apps/v1
kind: Deployment
metadata: {name: source-controller}
spec:
  template:
    spec:
      containers:
      - name: manager
        image: x
        volumeMounts: [{mountPath: /cache, name: cache}]
      volumes: [{emptyDir: {}, name: cache}]
"""


_LACKED = "kustomize-controller"


@pytest.mark.parametrize(
    ("text", "volumes", "args", "resources", "match"),
    [
        (_DEPLOYMENT, {}, {}, {}, "mounts volume"),
        ("kind: Namespace\nmetadata: {name: x}\n", {}, {}, {}, "holds no Deployment"),
        (_DEPLOYMENT, {"cache": "cache"}, {_LACKED: ["--x=1"]}, {}, _LACKED),
        (_DEPLOYMENT, {"cache": "cache"}, {}, {_LACKED: {"requests": {}}}, _LACKED),
    ],
    ids=["unnamed-volume", "no-deployment", "flag-unknown", "resources-unknown"],
)
def test_flux_components_refuses_an_install_it_cannot_fit(
    text, volumes, args, resources, match
):
    with pytest.raises(ValueError, match=match):
        flux_components(text, {}, "homelab-critical", volumes, args, resources)


def test_a_plain_scalar_only_go_yaml_reads_as_a_number_is_refused():
    """PyYAML reads `0o17` as a string and go-yaml as 15, so a dump would quote it."""
    install = _DEPLOYMENT.replace("image: x", "image: x\n        mode: 0o17")
    with pytest.raises(ValueError, match="plain scalar '0o17'"):
        flux_components(install, {}, "homelab-critical", {"cache": "cache"})


def test_kustomize_controller_runs_the_rollout_batch_plus_the_soaks_worker():
    width = int(shared_vars()["k8s_rollout_batch_width"])
    args = _pod(_flux_docs(), "kustomize-controller")["containers"][0]["args"]
    assert [a for a in args if a.startswith("--concurrent=")] == [
        f"--concurrent={width + 1}"
    ]
    assert chained_timeout.CONCURRENT == width


def test_each_controller_requests_its_measured_peak_and_keeps_the_limit():
    """The role's patch moves each memory request and one CPU limit; the rest stay upstream's."""
    docs = _flux_docs()
    resources = {n: _pod(docs, n)["containers"][0]["resources"] for n in CONTROLLERS}
    figures = {
        name: (r["requests"]["memory"], r["limits"]["memory"], r["limits"]["cpu"])
        for name, r in resources.items()
    }
    assert figures == {
        "kustomize-controller": ("288Mi", "1Gi", "2000m"),
        "source-controller": ("160Mi", "1Gi", "1000m"),
        "notification-controller": ("128Mi", "1Gi", "1000m"),
    }


def volume_backing(pod: dict, path: str) -> dict:
    """The volume of the first container's mount whose `mountPath` is the longest prefix of `path`."""
    container = pod["containers"][0]
    mounts = [
        m
        for m in container.get("volumeMounts", [])
        if path == m["mountPath"] or path.startswith(m["mountPath"].rstrip("/") + "/")
    ]
    mount = max(mounts, key=lambda m: len(m["mountPath"]))
    return next(v for v in pod["volumes"] if v["name"] == mount["name"])


def test_source_controllers_tuf_cache_is_memory_backed():
    # fact: k8s/roles/flux/CLAUDE.md#How the render meets the fleet guards
    pod = _pod(_flux_docs(), "source-controller")
    env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
    volume = volume_backing(pod, env["TUF_ROOT"])
    assert volume["emptyDir"]["medium"] == "Memory", volume


def test_source_controllers_legacy_tuf_client_caches_nothing_on_disk():
    # fact: k8s/roles/flux/CLAUDE.md#How the render meets the fleet guards
    pod = _pod(_flux_docs(), "source-controller")
    env = [e for e in pod["containers"][0]["env"] if e["name"] == "SIGSTORE_NO_CACHE"]
    assert env == [{"name": "SIGSTORE_NO_CACHE", "value": "true"}]
