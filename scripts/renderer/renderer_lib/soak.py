"""The shared kind `soak`: one Job per revision that judges the services the revision changed.

`bundle.bundle_files` renders it into every bundle (D5.3b2, `SHARED_KINDS`). The plan is
docs/archive/deploy/d5-bulk-move.md, *The soak as a Job (D5.3)*. The bundle gets:

- `flux/soak.yaml`, the Kustomization `soak`. It carries no `dependsOn` edges (D5 Open
  question 19): the Job waits at run time for each Kustomization in its scope to read Ready at
  R. A suspended tag's Kustomizations are listed in `homelab/suspended-deps`, through
  `ordering.drop_suspended`, because they are outside the soak's scope (D5.1b). With no
  edges the Job starts beside the tags, so its wait for them to read Ready at R gets
  `chained_timeout.promote_timeout` over the bundle's other Kustomizations, every one
  counted as changed. Its `timeout` adds the fleet W and two margins, so the Job's wait never
  outlives it;
- `cluster/soak/`: the Job `soak-<spec digest8>` in `flux-system`, which runs
  `scripts/renderer/job_files/flux_soak.py` with R's SHA in its arguments; the ConfigMap
  `soak-<content digest8>` holding that script, its read layer `soak_reads.py`, its pod
  reader `soak_pods.py`, its first-store reader `soak_stores.py`, byte copies of
  `flux_job_connect.py`, `flux_job_parse.py` and `scripts/deploy_tools/changed_set.py`, and
  `services.json`, the
  per-service map W reads; and the ServiceAccount `soak` with its RBAC, whose pod and ReplicaSet reads are a ClusterRole.

`services.json` maps each published tag to the longest `for:` among the Prometheus rules that
can page for it, critical or `verify="true"` and neither `shadow` nor `soak: "false"`, and to
the namespaces its tag renders into. A rule whose `service` label is absent or templated counts
for every tag, since any service's series can carry it.

The Job's spec embeds R's SHA, so its name moves on every commit. `digests.json` therefore
records `soak` over a render at `NORMALISED_REVISION` (C1), and a commit that moves nothing
else leaves `soak` out of C2's changed set. This module imports neither Ansible nor Jinja,
like `bundle.py`, which imports it.
"""

import json
import os
import re
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path

import yaml

from renderer.renderer_lib.manifest_yaml import dump, dump_all

from lib import prom_duration, yaml_fast
from lib.json_types import as_object, as_object_list
from lib.git import git_stdout
from renderer.renderer_lib.documents import parse_documents
from lib.estate import shared_vars
from lib.repo_paths import JOB_FILES, K8S_ROLES, REPO, SCRIPTS
from lib.tag_kinds import DEFERRED, split_kind
from renderer.renderer_lib.bundle import (
    CLUSTER_DIR,
    FLUX_DIR,
    FLUX_INDEX,
    FLUX_NAMESPACE,
    KUSTOMIZATION,
    kustomization_text,
    tag_kustomization,
)
from renderer.renderer_lib.digest8 import configmap_digest8, job_spec_digest8
from renderer.renderer_lib.ordering import (
    NO_EDGES,
    Edges,
    drop_suspended,
)

SOAK = "soak"
FILES = JOB_FILES
SCRIPT = FILES / "flux_soak.py"
READS = FILES / "soak_reads.py"
PODS = FILES / "soak_pods.py"
STORE_RECORDS = FILES / "soak_stores.py"
HELPER = FILES / "flux_job_connect.py"
PARSE = FILES / "flux_job_parse.py"
CHANGED_SET = SCRIPTS / "deploy_tools" / "changed_set.py"
CONDITIONS = SCRIPTS / "lib" / "k8s_conditions.py"
TAG_KINDS = SCRIPTS / "lib" / "tag_kinds.py"
SERVICES = "services.json"
RULES = K8S_ROLES / "observability" / "files" / "rules"
FLUX_DEFAULTS = K8S_ROLES / "flux" / "defaults" / "main.yml"
MOUNT = "/opt/soak"
SA_CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
# The SHA `digests.json` records `soak` at, so R's own SHA never moves its footprint.
NORMALISED_REVISION = "0" * 40
# kube-state-metrics' `scrape_interval` in observability's prometheus.yml.j2, which the Job
# uses to bound a scrape gap. test_renderer_soak.py fails a drift.
SCRAPE_SECONDS = 60
# `flux_soak.SCRAPE_AND_EVAL_SECONDS`: the scrape and the rule evaluation W adds to the longest
# `for:`. test_renderer_soak.py fails a drift.
SCRAPE_AND_EVAL_SECONDS = 120
# How far below the `timeout` the Job's `activeDeadlineSeconds` sits, and how far below the
# deadline less W its Kustomization wait ends, so each fails with its own message first.
DEADLINE_MARGIN_S = 60
_SHA = re.compile(r"[0-9a-f]{40}")


def resolve_revision(given: str | None, repo: Path = REPO) -> str:
    """R's SHA: `given`, or the checkout's `HEAD`, which the publish job pins to R.

    Raises:
        ValueError: `given` is not 40 hex characters, or git fails or prints anything else.
    """
    try:
        # Set only by render_diff_gates.snapshot(): a snapshot is an extracted tree with no
        # version-control metadata, and it may be rendered by an older renderer that has no
        # --revision flag to pass. The publish path sets neither, so it stays on HEAD.
        found = (
            given
            or os.getenv("HOMELAB_RENDER_REVISION")
            or git_stdout("rev-parse", "HEAD", cwd=repo)
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"git rev-parse HEAD failed: {exc}") from exc
    if not _SHA.fullmatch(found):
        raise ValueError(f"--revision takes a 40-hex commit SHA, not {found!r}")
    return found


def prometheus_seconds(duration: str) -> int:
    """A Prometheus duration such as `15m` or `1h30m`, in seconds.

    Raises:
        ValueError: any other form, milliseconds included.
    """
    found = prom_duration.seconds(str(duration), units=frozenset("smhdw"))
    if found is None:
        raise ValueError(f"the rule duration {duration!r} is not one the soak reads")
    return int(found)


def longest_for(rules: Path = RULES) -> dict[str | None, int]:
    """The longest `for:` among the rules the soak reads, by their `service` label.

    A rule counts when it is an alert, `severity: critical` or `verify: "true"`, not
    `shadow: "true"`, not `soak: "false"`, and not the Watchdog: the filter
    `flux_soak.ALERT_FILTER` reads ALERTS through. A rule with no `for:` counts 0. The key None
    collects every rule whose `service` label is absent or templated, which any service can fire.

    Raises:
        ValueError: a rule file is not YAML or a `for:` is not a duration.
    """
    found: dict[str | None, int] = {}
    for path in sorted(rules.glob("*.yaml")) if rules.is_dir() else ():
        try:
            document = as_object(yaml_fast.safe_load(path.read_text()) or {}, str(path))
        except yaml.YAMLError as exc:
            raise ValueError(f"{path.name} is not YAML: {exc}") from exc
        for group in as_object_list(document.get("groups"), f"{path.name} groups"):
            for rule in as_object_list(group.get("rules"), f"{path.name} rules"):
                labels = as_object(rule.get("labels") or {}, "labels")
                if (
                    "alert" not in rule
                    or rule["alert"] == "Watchdog"
                    or str(labels.get("shadow")) == "true"
                    # DECIDED: `soak: "false"` drops a rule from W and the soak's verdict but still
                    # pages; the soak then misses a deploy that trips that rule (#10603).
                    or str(labels.get("soak")) == "false"
                    or not (
                        labels.get("severity") == "critical"
                        or str(labels.get("verify")) == "true"
                    )
                ):
                    continue
                service = labels.get("service")
                key = None if service is None or "{{" in str(service) else str(service)
                wait = prometheus_seconds(str(rule["for"])) if "for" in rule else 0
                found[key] = max(found.get(key, 0), wait)
    return found


def _namespaces(files: Mapping[str, str]) -> set[str]:
    """Every namespace a directory's documents sit in, and every Namespace it creates."""
    found = set()
    for obj, _ in parse_documents(files.values()):
        if obj.kind == "Namespace" and obj.name:
            found.add(obj.name)
        elif obj.namespace:
            found.add(obj.namespace)
    return found


def service_map(
    tags: Iterable[str],
    directories: Mapping[str, Mapping[str, str]],
    longest: Mapping[str | None, int],
) -> dict[str, dict]:
    """`services.json`: each tag's longest `for:` in seconds, and the namespaces it renders into.

    Args:
        tags: The published tags; the soak's services are tag names, as the `service` label
            of `homelab:pod_service:info` is.
        directories: Each rendered directory's name under `cluster/` mapped to its files.
            `<tag>` and `<tag>-deferred` hold the tag's workloads.
        longest: `longest_for`.
    """
    anywhere = longest.get(None, 0)
    return {
        tag: {
            "for": max(longest.get(tag, 0), anywhere),
            "namespaces": sorted(
                _namespaces(directories.get(tag, {}))
                | _namespaces(directories.get(DEFERRED.name(tag), {}))
            ),
        }
        for tag in sorted(set(tags))
    }


def fleet_wait(services: Mapping[str, Mapping], stabilise: int) -> int:
    """W for a scope of every service in `services`, as `flux_soak.wait_seconds` computes it."""
    longest = max((entry["for"] for entry in services.values()), default=0)
    return max(stabilise, longest) + SCRAPE_AND_EVAL_SECONDS


def _binding(kind: str, namespace: str | None) -> dict:
    """The `soak` ServiceAccount's binding to the `kind` named `soak`, in `namespace` or none."""
    metadata = {"name": SOAK} | ({"namespace": namespace} if namespace else {})
    return {
        "apiVersion": "rbac.authorization.k8s.io/v1",
        "kind": f"{kind}Binding",
        "metadata": metadata,
        "roleRef": {
            "apiGroup": "rbac.authorization.k8s.io",
            "kind": kind,
            "name": SOAK,
        },
        "subjects": [
            {"kind": "ServiceAccount", "name": SOAK, "namespace": FLUX_NAMESPACE}
        ],
    }


def rbac() -> list[dict]:
    """The ServiceAccount `soak` and the reads `flux_soak.py` makes, no more.

    In `flux-system` it reads the OCIRepositories `homelab` and `last-good`, every
    Kustomization, and the Events that date `homelab`'s artifact. A ClusterRole lets it list pods and read ReplicaSets, the hop from a
    Deployment's pod to its Deployment, in any namespace. The grant is cluster-wide because a
    Role in a namespace that a tag's own revision creates would fail `soak`'s apply on that
    revision: `soak` has no `dependsOn` edges, so Flux may apply it before the tag.
    `snapshot.rbac` puts its PVC read in a ClusterRole for the same reason.
    """
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": SOAK, "namespace": FLUX_NAMESPACE},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": SOAK, "namespace": FLUX_NAMESPACE},
            "rules": [
                {
                    "apiGroups": ["source.toolkit.fluxcd.io"],
                    "resources": ["ocirepositories"],
                    "verbs": ["get", "list"],
                },
                {
                    "apiGroups": ["kustomize.toolkit.fluxcd.io"],
                    "resources": ["kustomizations"],
                    "verbs": ["get", "list"],
                },
                {"apiGroups": [""], "resources": ["events"], "verbs": ["list"]},
            ],
        },
        _binding("Role", FLUX_NAMESPACE),
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": SOAK},
            "rules": [
                {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
                {
                    "apiGroups": ["apps"],
                    "resources": ["replicasets"],
                    "verbs": ["get", "list"],
                },
            ],
        },
        _binding("ClusterRole", None),
    ]


def _settings() -> dict:
    """The group variables the Job reads: the rollout floor of W and Prometheus's namespace."""
    found = shared_vars()
    return {
        "stabilise": int(found["k8s_rollout_stabilise_seconds"]),
        "observability": str(found["k8s_observability_namespace"]),
    }


def soak_files(
    revision: str,
    tags: Iterable[str],
    directories: Mapping[str, Mapping[str, str]],
    suspended: Iterable[str] = (),
    rules: Path = RULES,
    kustomizations: Iterable[dict] = (),
) -> dict[str, str]:
    """The `soak` kind's files by bundle path: `flux/soak.yaml` and `cluster/soak/`.

    Args:
        revision: R's commit SHA, which the Job passes the script, or `NORMALISED_REVISION`.
        tags: The published tags.
        directories: Each rendered directory's name under `cluster/` mapped to its files.
        suspended: The tags whose role sets `flux_suspend: true`. Each of their
            Kustomizations is listed in `homelab/suspended-deps`.
        rules: The Prometheus rule files `longest_for` reads; a test passes a fixture.
        kustomizations: Every other Kustomization in the bundle. The Job's wait for the
            changed ones to read Ready at R is their chained timeout with all of them
            changed, because the render cannot know which of them R changes (D5, *Its
            timeout*, under Open question 19).

    Raises:
        ValueError: a rule's `for:` is not a duration.
    """
    tags = sorted(set(tags))
    settings = _settings()
    services = service_map(tags, directories, longest_for(rules))
    wait = fleet_wait(services, settings["stabilise"])
    # Function-level: a host render imports this module, and must not open deploy_tools.
    from deploy_tools.chained_timeout import promote_timeout

    ready = promote_timeout(list(kustomizations))
    deadline = ready + wait + DEADLINE_MARGIN_S
    timeout = deadline + DEADLINE_MARGIN_S
    owned = frozenset(name for name in directories if split_kind(name)[0] in tags)
    # Every Kustomization the soak would wait on, routed through the one suspend step so a
    # suspended tag's names land in the annotation; `kept` is dropped, since the soak waits
    # at run time rather than through `dependsOn`.
    edges = drop_suspended({SOAK: Edges(owned | frozenset(tags))}, suspended)[SOAK]
    kustomization = tag_kustomization(
        SOAK,
        False,
        f"{timeout}s",
        edges=Edges(suspended=edges.suspended) if edges.suspended else NO_EDGES,
    )
    configmap: dict = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "", "namespace": FLUX_NAMESPACE},
        "data": {
            SCRIPT.name: SCRIPT.read_text(),
            READS.name: READS.read_text(),
            PODS.name: PODS.read_text(),
            STORE_RECORDS.name: STORE_RECORDS.read_text(),
            HELPER.name: HELPER.read_text(),
            PARSE.name: PARSE.read_text(),
            CHANGED_SET.name: CHANGED_SET.read_text(),
            CONDITIONS.name: CONDITIONS.read_text(),
            TAG_KINDS.name: TAG_KINDS.read_text(),
            SERVICES: json.dumps(services, sort_keys=True, indent=1) + "\n",
        },
    }
    configmap["metadata"]["name"] = f"{SOAK}-{configmap_digest8(configmap)}"
    prometheus = f"http://prometheus.{settings['observability']}.svc.cluster.local:9090"
    args = {
        "--revision": revision,
        "--services": f"{MOUNT}/{SERVICES}",
        "--stabilise-seconds": str(settings["stabilise"]),
        "--scrape-seconds": str(SCRAPE_SECONDS),
        "--wait-seconds": str(ready),
        "--prometheus": prometheus,
    }
    job: dict = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": "",
            "namespace": FLUX_NAMESPACE,
            "annotations": {"homelab/job-kind": SOAK},
        },
        "spec": {
            # A retry would judge R twice, and the second pod would read the first's
            # restarts as its own.
            "backoffLimit": 0,
            "activeDeadlineSeconds": deadline,
            "template": {
                # Prometheus's fence admits `app: soak` from flux-system (D5.3a). The label
                # must sit on the pod template, which is what a NetworkPolicy reads.
                "metadata": {"labels": {"app": SOAK}},
                "spec": {
                    "serviceAccountName": SOAK,
                    "restartPolicy": "Never",
                    "enableServiceLinks": False,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 65534,
                        "runAsGroup": 65534,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [
                        {
                            # D5.3b3's annotation query selects `container="soak"`.
                            "name": SOAK,
                            "image": str(
                                as_object(
                                    yaml_fast.safe_load(FLUX_DEFAULTS.read_text()),
                                    str(FLUX_DEFAULTS),
                                )["flux_job_image"]
                            ),
                            "command": ["python3", f"{MOUNT}/{SCRIPT.name}"],
                            "args": [part for pair in args.items() for part in pair],
                            "env": [
                                {"name": "SSL_CERT_FILE", "value": SA_CA},
                                {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                            ],
                            "resources": {
                                "requests": {"cpu": "10m", "memory": "32Mi"},
                                "limits": {"memory": "64Mi"},
                            },
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]},
                            },
                            "volumeMounts": [
                                {"name": "script", "mountPath": MOUNT, "readOnly": True}
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "script",
                            "configMap": {"name": configmap["metadata"]["name"]},
                        }
                    ],
                },
            },
        },
    }
    job["metadata"]["name"] = f"{SOAK}-{job_spec_digest8(job)}"
    cluster = {
        "configmap.yaml": dump(configmap),
        "job.yaml": dump(job),
        "rbac.yaml": dump_all(rbac()),
    }
    cluster[KUSTOMIZATION] = kustomization_text(cluster)
    files = {f"{CLUSTER_DIR}/{SOAK}/{name}": text for name, text in cluster.items()}
    files[f"{FLUX_DIR}/{SOAK}.yaml"] = dump(kustomization)
    return files


def soak_pair(
    revision: str | None,
    tags: Iterable[str],
    directories: Mapping[str, Mapping[str, str]],
    suspended: Iterable[str],
    flux: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """The soak's files at `NORMALISED_REVISION`, for `digests.json`, and as published.

    Args:
        revision: R's SHA, or None to publish the normalised render.
        tags: The published tags.
        directories: Each rendered directory's name under `cluster/` mapped to its files.
        suspended: The tags whose role sets `flux_suspend: true`.
        flux: The bundle's other `flux/` files, `flux/kustomization.yaml` included. The
            published files carry that index again, now listing `soak.yaml`.
    """
    parsed = [
        (obj, doc)
        for obj, doc in parse_documents(
            text for path, text in sorted(flux.items()) if path != FLUX_INDEX
        )
        if obj.kind == "Kustomization"
    ]
    others = [doc for _, doc in parsed]
    # A `--role` render may publish a tag whose edge names a flux-owned tag it leaves out.
    # Flux applies that one from its own render, so it adds nothing to this bundle's chain.
    held = {obj.name for obj, _ in parsed}
    for doc in others:
        spec = doc["spec"]
        kept = [d for d in spec.get("dependsOn") or [] if d.get("name") in held]
        spec.pop("dependsOn", None)
        if kept:
            spec["dependsOn"] = kept
    normal = soak_files(
        NORMALISED_REVISION, tags, directories, suspended, kustomizations=others
    )
    published = (
        soak_files(revision, tags, directories, suspended, kustomizations=others)
        if revision
        else normal
    )
    listed = {p for p in {**flux, **published} if p.startswith(f"{FLUX_DIR}/")}
    index = kustomization_text(p.split("/", 1)[1] for p in listed - {FLUX_INDEX})
    return normal, published | {FLUX_INDEX: index}
