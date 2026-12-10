"""The flux role's vendored install: its header, its digests, its fence and its rollouts.

`k8s/roles/flux/files/gotk-components.yaml` is generated, never edited, and
the role's builder fits it to the fleet guards through `flux_components`. Each property here is one the fleet guards cannot see:

- the header names the `flux_version` the file was generated at, so a Renovate bump of the
  version alone fails here rather than deploying the old release under a new name;
- every controller image is pinned by digest, which the fleet digest rule reads from `*_image`
  defaults only;
- no NetworkPolicy in `flux-system` admits every namespace, which the two dropped upstream
  policies did;
- a changed Secret render rolls no controller, because each `flux_controllers` entry declares
  `restart_on: []` and no controller pod reads the notification Secrets;
- kustomize-controller's `--concurrent` equals `k8s_rollout_batch_width` plus the soak's one
  worker, and the width alone is the figure `chained_timeout.py` derives `verify`'s queueing
  term from;
- source-controller's `TUF_ROOT` sits on a memory-backed volume, so an unclean reboot cannot
  leave a truncated Sigstore cache that fails every signature check, and its legacy TUF
  client keeps no cache on disk at all.

The sync objects' properties are in test_flux_sync.py.

Run: uv run pytest tests/k8s/workloads/test_flux_role.py
"""

import copy
import re

from deploy_tools import chained_timeout
import pytest
from lib.estate import shared_vars
from renderer.renderer_lib.manifest_yaml import dump_manifests
from renderer.template_filters.flux_components import flux_components

from _helpers import load_defaults, K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object_list
from _k8s_render import rendered_docs
from test_volume_names_descriptive import volume_names

FLUX = K8S_ROLES / "flux"
VENDORED = FLUX / "files" / "gotk-components.yaml"
CONTROLLERS = frozenset(
    {"source-controller", "kustomize-controller", "notification-controller"}
)
_DIGEST_PINNED = re.compile(r"^[^@\s]+:[^@\s]+@sha256:[0-9a-f]{64}$")


def _flux_docs() -> list[dict]:
    return [doc for role, _tpl, doc in rendered_docs() if role == "flux"]


def _flux_version() -> str:
    return load_defaults(FLUX)["flux_version"]


# --- The header names the version -------------------------------------------------------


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


def test_header_names_version_is_flagged_on_a_bump_that_skipped_regeneration():
    """The red half: Renovate rewrote `flux_version`, and the file still says the old one."""
    stale = VENDORED.read_text().replace(" --version=v", " --version=old-v", 1)
    assert not header_names_version(stale, _flux_version())


def test_header_names_version_is_flagged_on_a_hand_edited_pipeline_line():
    """The red half the pipeline line alone misses: line 1 says the new release, and the body
    flux generated still says the old one."""
    version = _flux_version()
    first, body = VENDORED.read_text().split("\n", 1)
    edited = first.replace(f"--version={version}", "--version=v99.0.0") + "\n" + body
    assert " --version=v99.0.0 " in edited.split("\n", 1)[0]
    assert not header_names_version(edited, "v99.0.0")


# --- The images are pinned by digest ----------------------------------------------------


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
    docs = copy.deepcopy(_flux_docs())
    deployment = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == "kustomize-controller"
    )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    container["image"] = container["image"].split("@", 1)[0]
    assert unpinned_images(docs)["kustomize-controller"] == [container["image"]]


# --- No policy in flux-system admits every namespace ------------------------------------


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


# --- A changed Secret render rolls no controller ----------------------------------------


# --- The filter refuses what it cannot fit ----------------------------------------------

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


@pytest.mark.parametrize(
    "text",
    [_DEPLOYMENT, "apiVersion: v1\nkind: Namespace\nmetadata: {name: flux-system}\n"],
    ids=["unnamed-volume", "no-deployment"],
)
def test_flux_components_refuses_an_install_it_cannot_fit(text):
    with pytest.raises(ValueError, match=r"mounts volume|holds no Deployment"):
        flux_components(text, {}, "homelab-critical", {})


def test_a_plain_scalar_only_go_yaml_reads_as_a_number_is_refused():
    """PyYAML reads `0o17` as a string and go-yaml as 15, so a dump would quote it."""
    install = _DEPLOYMENT.replace("image: x", "image: x\n        mode: 0o17")
    with pytest.raises(ValueError, match="plain scalar '0o17'"):
        flux_components(install, {}, "homelab-critical", {"cache": "cache"})


def test_the_volume_name_guard_reads_the_renamed_volumes():
    """The volume-name guard scans rendered `- name:` lines under `volumes:`. A sequence
    written at its key's own column reads to it as the end of the block, so it collected no
    name from this filter's first output and passed while checking nothing."""
    out = flux_components(_DEPLOYMENT, {}, "homelab-critical", {"cache": "cache"})
    assert volume_names(dump_manifests(out)) == {
        "volumes": {"source-controller-cache"},
        "volumeMounts": {"source-controller-cache"},
    }, out


# --- kustomize-controller runs as wide as the rollout batch -----------------------------


def _manager_args(docs: list[dict], deployment: str) -> list[str]:
    doc = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment
    )
    return doc["spec"]["template"]["spec"]["containers"][0]["args"]


def test_kustomize_controller_runs_the_rollout_batch_plus_the_soaks_worker():
    width = int(shared_vars()["k8s_rollout_batch_width"])
    args = _manager_args(_flux_docs(), "kustomize-controller")
    assert [a for a in args if a.startswith("--concurrent=")] == [
        f"--concurrent={width + 1}"
    ]
    assert chained_timeout.CONCURRENT == width


def test_a_controller_flag_replaces_upstreams_value_for_it():
    install = _DEPLOYMENT.replace(
        "image: x", "image: x\n        args: [--concurrent=4, --a]"
    )
    docs = flux_components(
        install, {}, "c", {"cache": "cache"}, {"source-controller": ["--concurrent=5"]}
    )
    assert _manager_args(docs, "source-controller") == ["--a", "--concurrent=5"]


def test_a_flag_for_a_deployment_the_install_lacks_is_refused():
    with pytest.raises(ValueError, match="kustomize-controller"):
        flux_components(
            _DEPLOYMENT,
            {},
            "c",
            {"cache": "cache"},
            {"kustomize-controller": ["--x=1"]},
        )


def _manager_resources(docs: list[dict], deployment: str) -> dict:
    doc = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment
    )
    return doc["spec"]["template"]["spec"]["containers"][0]["resources"]


def test_kustomize_controller_requests_its_measured_peak_and_keeps_the_limit():
    docs = _flux_docs()
    kustomize = _manager_resources(docs, "kustomize-controller")
    assert kustomize["requests"]["memory"] == "192Mi"
    assert kustomize["limits"]["memory"] == "1Gi"
    for other in ("source-controller", "notification-controller"):
        assert _manager_resources(docs, other)["requests"]["memory"] == "64Mi"


def test_a_controller_resources_patch_replaces_only_the_keys_it_names():
    install = _DEPLOYMENT.replace(
        "image: x",
        "image: x\n        resources: {limits: {memory: 1Gi}, requests: {memory: 64Mi, cpu: 50m}}",
    )
    docs = flux_components(
        install,
        {},
        "c",
        {"cache": "cache"},
        {},
        {"source-controller": {"requests": {"memory": "192Mi"}}},
    )
    assert _manager_resources(docs, "source-controller") == {
        "limits": {"memory": "1Gi"},
        "requests": {"memory": "192Mi", "cpu": "50m"},
    }


def test_resources_for_a_deployment_the_install_lacks_are_refused():
    with pytest.raises(ValueError, match="kustomize-controller"):
        flux_components(
            _DEPLOYMENT,
            {},
            "c",
            {"cache": "cache"},
            {},
            {"kustomize-controller": {"requests": {"memory": "192Mi"}}},
        )


# --- source-controller's TUF cache does not survive a reboot ------------------------------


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


def _pod(docs: list[dict], deployment: str) -> dict:
    return next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == deployment
    )["spec"]["template"]["spec"]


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


def test_a_tuf_root_under_a_disk_volume_is_mounted_from_memory():
    install = _DEPLOYMENT.replace(
        "image: x",
        "image: x\n        env: [{name: TUF_ROOT, value: /cache/.sigstore},"
        " {name: SIGSTORE_NO_CACHE, value: 'false'}]",
    )
    docs = flux_components(install, {}, "c", {"cache": "cache"})
    pod = _pod(docs, "source-controller")
    assert volume_backing(pod, "/cache/.sigstore") == {
        "name": "source-controller-tuf",
        "emptyDir": {"medium": "Memory", "sizeLimit": "16Mi"},
    }
    assert volume_backing(pod, "/cache/other")["name"] == "source-controller-cache"
    assert pod["containers"][0]["env"] == [
        {"name": "TUF_ROOT", "value": "/cache/.sigstore"},
        {"name": "SIGSTORE_NO_CACHE", "value": "true"},
    ]


# --- This PR's Secrets roll no controller -------------------------------------------------


def pod_secret_refs(docs: list[dict]) -> dict[str, set[str]]:
    """{Deployment name: Secret names its pod spec reads through env, envFrom or a volume}."""
    found = {}
    for doc in docs:
        if doc.get("kind") != "Deployment":
            continue
        pod = doc["spec"]["template"]["spec"]
        names = {
            v["secret"]["secretName"] for v in pod.get("volumes", []) if "secret" in v
        }
        for c in pod.get("initContainers", []) + pod["containers"]:
            names |= {
                e["secretRef"]["name"] for e in c.get("envFrom", []) if "secretRef" in e
            }
            names |= {
                e["valueFrom"]["secretKeyRef"]["name"]
                for e in c.get("env", [])
                if "secretKeyRef" in e.get("valueFrom", {})
            }
        found[doc["metadata"]["name"]] = names
    return found


def _rendered_secret_names() -> set[str]:
    return {
        d["metadata"]["name"]
        for role, tpl, d in rendered_docs()
        if role == "flux"
        and tpl in {"secret.yaml", "github-status-secret.yaml"}
        and d["kind"] == "Secret"
    }


def test_no_controller_reads_the_notification_secrets_through_its_pod_spec():
    """`secret.yaml` moves the secret render on every rotation, and no controller rolls for
    it. That holds only while no controller pod reads these Secrets, because
    notification-controller reads them through the API on each event."""
    secrets = _rendered_secret_names()
    assert secrets == {
        "flux-github-status",
        "flux-discord",
        "flux-break-glass-key",
    }, secrets
    refs = pod_secret_refs(_flux_docs())
    assert set(refs) == CONTROLLERS, refs
    assert not any(names & secrets for names in refs.values()), refs


def test_pod_secret_refs_is_flagged_on_an_envfrom_secret():
    docs = copy.deepcopy(_flux_docs())
    deployment = next(
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"]["name"] == "notification-controller"
    )
    deployment["spec"]["template"]["spec"]["containers"][0].setdefault(
        "envFrom", []
    ).append({"secretRef": {"name": "flux-discord"}})
    assert pod_secret_refs(docs)["notification-controller"] == {"flux-discord"}
