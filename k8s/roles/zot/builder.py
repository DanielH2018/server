"""zot's manifests: the registry, its config and Service, its writer Secret, and the tagger.

`files/zot_tagger.py` holds what a tagger run does; `tagger.yaml` schedules it.
"""

import json
from pathlib import Path

from lib.role_files import repo_file_path
from renderer.builders import workload
from renderer.builders.payload import opaque_secret, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

NAME = "zot"
TAGGER = "zot-tagger"
WRITER_SECRET = "zot-writer"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [_config_map(ctx), _deployment(ctx)],
        "networkpolicy.yaml": [_network_policy(ctx)],
        "secret.yaml": [
            opaque_secret(
                ctx, WRITER_SECRET, {"password": f"{ctx['zot_writer_password']}"}
            )
        ],
        "service.yaml": [_service(ctx)],
        "tagger-rbac.yaml": _tagger_rbac(ctx),
        "tagger.yaml": _tagger(ctx),
    }


def zot_config(ctx: Context) -> Manifest:
    """zot's `config.json`: storage and retention, auth, and one sync registry per upstream."""
    built_repositories = "ghcr/" + ctx["k8s_ghcr_pull_host"].split("/", 1)[1] + "/**"
    return {
        "distSpecVersion": "1.1.1",
        "storage": {
            "rootDirectory": "/var/lib/zot",
            "gc": True,
            "gcDelay": "1h",
            "gcInterval": ctx["zot_k8s_gc_interval"],
            "retention": {
                "delay": ctx["zot_k8s_retention_delay"],
                # zot applies the first policy whose pattern matches, so the built images'
                # longer tag count comes first.
                "policies": [
                    _retention(ctx, built_repositories, ctx["zot_k8s_keep_built_tags"]),
                    _retention(ctx, "**", ctx["zot_k8s_keep_tags"]),
                ],
            },
        },
        "http": {
            "address": "0.0.0.0",
            "port": str(ctx["k8s_zot_port"]),
            "writeTimeout": "30m",
            "compat": ["docker2s2"],
            "auth": {"htpasswd": {"path": "/etc/zot-auth/htpasswd"}},
            "accessControl": {
                "repositories": {
                    "**": {
                        "anonymousPolicy": ["read"],
                        "policies": [
                            {
                                "users": [ctx["zot_k8s_writer_user"]],
                                "actions": ["read", "create", "update", "delete"],
                            }
                        ],
                    }
                }
            },
        },
        "log": {"level": "info"},
        "extensions": {
            "sync": {
                "enable": True,
                "registries": [
                    {
                        "urls": [upstream["url"]],
                        "onDemand": True,
                        "tlsVerify": True,
                        "maxRetries": ctx["zot_k8s_sync_max_retries"],
                        "retryDelay": "5s",
                        "syncTimeout": "30m",
                        "content": [
                            {"prefix": "**", "destination": "/" + upstream["prefix"]}
                        ],
                    }
                    for upstream in ctx["k8s_zot_upstreams"]
                ],
            }
        },
    }


def _retention(ctx: Context, repositories: str, keep_tags: int) -> Manifest:
    """One retention policy: every `keep-` tag, then the newest `keep_tags` tag names."""
    return {
        "repositories": [repositories],
        "deleteReferrers": False,
        "deleteUntagged": True,
        "keepTags": [
            {"patterns": ["^keep-"]},
            {"mostRecentlyPushedCount": keep_tags},
        ],
        "keepUntagged": {"mostRecentlyPushedCount": ctx["zot_k8s_keep_untagged"]},
    }


def _config_map(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "zot-config", "namespace": ctx["k8s_namespace"]},
        "data": {"config.json": json.dumps(zot_config(ctx), sort_keys=True, indent=2)},
    }


def _deployment(ctx: Context) -> Manifest:
    port = ctx["k8s_zot_port"]
    uid = ctx["zot_k8s_uid"]
    htpasswd = {
        "name": "zot-htpasswd",
        "image": ctx["zot_k8s_htpasswd_image"],
        "imagePullPolicy": "IfNotPresent",
        # Hashes the writer's password at pod start, so the password is the one stored
        # value and a rotation cannot leave a stale hash beside it.
        "command": [
            "sh",
            "-c",
            'printf %s "$ZOT_WRITER_PASSWORD" | htpasswd -niB "$ZOT_WRITER_USER"'
            " > /etc/zot-auth/htpasswd",
        ],
        "env": [
            {"name": "ZOT_WRITER_USER", "value": ctx["zot_k8s_writer_user"]},
            workload.secret_env("ZOT_WRITER_PASSWORD", WRITER_SECRET, "password"),
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [{"name": "zot-auth", "mountPath": "/etc/zot-auth"}],
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="32Mi", cpu_request="10m", mem_request="8Mi"
        ),
    }
    probe = {"httpGet": {"path": "/v2/", "port": port}}
    zot = {
        "name": NAME,
        "image": ctx["zot_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {
                "name": NAME,
                "containerPort": port,
                # Loopback only: anyone may pull, so the registry must not face the LAN.
                "hostIP": ctx["k8s_zot_host_ip"],
                "hostPort": port,
            }
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "zot-config", "mountPath": "/etc/zot", "readOnly": True},
            {"name": "zot-data", "mountPath": "/var/lib/zot"},
            {"name": "zot-auth", "mountPath": "/etc/zot-auth", "readOnly": True},
            {"name": "zot-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {**probe, "initialDelaySeconds": 5, "periodSeconds": 10},
        "livenessProbe": {**probe, "initialDelaySeconds": 15, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit=ctx["zot_k8s_cpu_limit"],
            mem_limit=ctx["zot_k8s_mem_limit"],
            cpu_request=ctx["zot_k8s_cpu_request"],
            mem_request=ctx["zot_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: RWO claim and node-exclusive hostPort.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline-exempt": "true"}},
                "spec": {
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_zot_node"]},
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], NAME),
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "initContainers": [htpasswd],
                    "containers": [zot],
                    "volumes": [
                        {"name": "zot-config", "configMap": {"name": "zot-config"}},
                        {
                            "name": "zot-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["zot_k8s_claim"]
                            },
                        },
                        {
                            "name": "zot-auth",
                            "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"},
                        },
                        {"name": "zot-tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                    ],
                },
            },
        },
    }


def _network_policy(ctx: Context) -> Manifest:
    """Who may reach zot's port. Reaching it is reading zot; a write also needs the writer.

    Three kinds of caller: containerd, whose pulls arrive SNAT'd to daniel-box's cni0 gateway
    over the loopback hostPort or to daniel-server's flannel.1 address over the ClusterIP,
    which only an ipBlock admits; the tagger's pods; and source-controller, for break-glass.
    """
    port = [{"protocol": "TCP", "port": ctx["k8s_zot_port"]}]
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": NAME}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {"ipBlock": {"cidr": ctx["k3s_cni0_gateways"][0]}},
                        {"ipBlock": {"cidr": ctx["k3s_flannel_node_ips"][1]}},
                        {"podSelector": {"matchLabels": {"app": TAGGER}}},
                    ],
                    "ports": port,
                },
                # DECIDED: a standing grant for source-controller to zot, not a hand-applied
                # policy at break-glass time. Break-glass points the OCIRepository `homelab`
                # at zot's local `homelab-manifests` repository, so source-controller must
                # reach this port before it can fetch the artifact. A rule rendered only
                # under `flux_break_glass` would sit inside that artifact, so the operator
                # would still apply it by hand on the way in. The cost is small: an
                # anonymous caller may only read here, and every image zot serves is public
                # upstream or a bundle source-controller already fetches.
                # namespaceSelector and podSelector are sibling keys in ONE peer, so they
                # AND: the source-controller pods in flux-system only. As two items they
                # would OR, admitting every flux-system pod and any `app: source-controller`
                # pod in the workload namespace.
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": "flux-system"
                                }
                            },
                            "podSelector": {
                                "matchLabels": {"app": "source-controller"}
                            },
                        }
                    ],
                    "ports": port,
                },
            ],
        },
    }


def _service(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Pinned: an agent's registries.yaml names it, and containerd resolves no
            # cluster DNS.
            "clusterIP": ctx["k8s_zot_cluster_ip"],
            "selector": {"app": NAME},
            "ports": [{"name": NAME, "port": ctx["k8s_zot_port"], "targetPort": NAME}],
        },
    }


def _tagger_rbac(ctx: Context) -> list[Manifest]:
    """The tagger's identity, read-only over the six workload kinds in every namespace.

    It reads the images every workload names, so the grant is a ClusterRole.
    `tests/k8s/rbac/test_rbac_against_rest_script.py` runs the script's main with a
    recording client and holds this grant to the calls it records.
    """
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": TAGGER, "namespace": ctx["k8s_namespace"]},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": TAGGER},
            "rules": [
                {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]},
                {
                    "apiGroups": ["apps"],
                    "resources": ["deployments", "statefulsets", "daemonsets"],
                    "verbs": ["list"],
                },
                {
                    "apiGroups": ["batch"],
                    "resources": ["cronjobs", "jobs"],
                    "verbs": ["list"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": TAGGER},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": TAGGER,
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": TAGGER,
                    "namespace": ctx["k8s_namespace"],
                }
            ],
        },
    ]


def _tagger(ctx: Context) -> list[Manifest]:
    """The ConfigMap that carries the tagger's script, then the CronJob that runs it."""
    namespace = ctx["k8s_namespace"]
    connect = repo_file_path(
        Path(ctx["role_path"]), "scripts/renderer/job_files/flux_job_connect.py"
    )
    prefixes = {
        upstream["host"]: upstream["prefix"] for upstream in ctx["k8s_zot_upstreams"]
    }
    container = {
        "name": TAGGER,
        "image": ctx["zot_k8s_tagger_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/jobs/zot_tagger.py"],
        "env": [
            {
                "name": "ZOT_URL",
                "value": f"http://zot.{namespace}.svc.cluster.local:{ctx['k8s_zot_port']}",
            },
            {"name": "ZOT_UPSTREAMS", "value": json.dumps(prefixes, sort_keys=True)},
            {"name": "ZOT_PLATFORM", "value": ctx["zot_k8s_tagger_platform"]},
            {
                "name": "ZOT_NEW_PER_RUN",
                "value": str(ctx["zot_k8s_tagger_new_per_run"]),
            },
            {"name": "ZOT_USER", "value": ctx["zot_k8s_writer_user"]},
            workload.secret_env("ZOT_PASSWORD", WRITER_SECRET, "password"),
            # The API server's CA, which the automounted token volume carries.
            {
                "name": "SSL_CERT_FILE",
                "value": "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            },
            # The ConfigMap mount is read-only, so Python cannot write __pycache__ there.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            {"name": "PYTHONUNBUFFERED", "value": "1"},
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": "zot-tagger-code", "mountPath": "/jobs", "readOnly": True}
        ],
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="128Mi", cpu_request="10m", mem_request="48Mi"
        ),
    }
    pod = {
        "restartPolicy": "Never",
        "enableServiceLinks": False,
        "serviceAccountName": TAGGER,
        "automountServiceAccountToken": True,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 65534,
            "runAsGroup": 65534,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "priorityClassName": "homelab-best-effort",
        "containers": [container],
        "volumes": [{"name": "zot-tagger-code", "configMap": {"name": TAGGER}}],
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": TAGGER, "namespace": namespace},
            "data": {
                "zot_tagger.py": role_file(ctx, "files/zot_tagger.py") + "\n",
                "flux_job_connect.py": connect.read_text().rstrip() + "\n",
            },
        },
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {"name": TAGGER, "namespace": namespace},
            "spec": {
                "schedule": ctx["zot_k8s_tagger_schedule"],
                "timeZone": "Etc/UTC",
                "concurrencyPolicy": "Forbid",
                # A missed run is not made up: the next one reads the workloads again.
                "startingDeadlineSeconds": 300,
                "successfulJobsHistoryLimit": 1,
                "failedJobsHistoryLimit": 2,
                "jobTemplate": {
                    "metadata": {"labels": {"app": TAGGER}},
                    "spec": {
                        "activeDeadlineSeconds": ctx["zot_k8s_tagger_deadline_seconds"],
                        # No retry: the next run is one period away.
                        "backoffLimit": 0,
                        "ttlSecondsAfterFinished": ctx[
                            "zot_k8s_tagger_job_ttl_seconds"
                        ],
                        "template": {
                            "metadata": {
                                "labels": {"app": TAGGER, "netpol-baseline": "enforced"}
                            },
                            "spec": pod,
                        },
                    },
                },
            },
        },
    ]
