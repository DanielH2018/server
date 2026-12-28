"""artifacts' manifests: the known-services file, the Deployment, its outbound policy, and its entry's Service, routes and Middleware."""

import json

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.entry_fields import entry_names

# Every page takes its scripts, styles and images from this host or from inside itself, and
# sends its requests and forms here. The server's own pages and the reports need inline code.
CONTENT_SECURITY_POLICY = (
    "default-src 'self' 'unsafe-inline' data: blob:; object-src 'none'; "
    "base-uri 'self'; form-action 'self'"
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, extra_middlewares=["csp-artifacts"]
        ),
        "middleware.yaml": [csp_middleware(ctx)],
        "networkpolicy.yaml": [edge.egress(ctx, "artifacts", internet=False)],
        "service.yaml": [edge.default_service(ctx)],
    }


def csp_middleware(ctx: Context) -> Manifest:
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        # Per-role because Traefik's allowCrossNamespace is off.
        "metadata": {"name": "csp-artifacts", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "headers": {
                "customResponseHeaders": {
                    "Content-Security-Policy": CONTENT_SECURITY_POLICY
                }
            }
        },
    }


def configmap(ctx: Context) -> Manifest:
    """The service names the indexer tags documents with.

    They come from the service list, plus the platform and retired names in this role's defaults.
    """
    names = {
        *entry_names(ctx["services"]),
        *ctx["artifacts_platform_services"],
        *ctx["artifacts_retired_services"],
    }
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "artifacts-server", "namespace": ctx["k8s_namespace"]},
        "data": {"known_services.json": json.dumps(sorted(names)) + "\n"},
    }


def _host_dir(name: str, path: str) -> Manifest:
    """A hostPath volume over a directory the host already holds.

    `Directory`, not `DirectoryOrCreate`: the kubelet would create a missing one as root,
    and the sync that fills it could not write. The host package creates each tree.
    """
    return {"name": name, "hostPath": {"path": path, "type": "Directory"}}


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    node = ctx["artifacts_k8s_node"]
    # Each tree the index lists as a host, by volume name: its host path and its name under
    # /srv/artifacts. An empty agent or triage directory drops its tree.
    trees = [(f"artifacts-{node}", ctx["artifacts_host_dir"], node)]
    if ctx["artifacts_agent_dir"]:
        trees.append(("artifacts-agent", ctx["artifacts_agent_dir"], f"{node}-claude"))
    if ctx["artifacts_triage_dir"]:
        trees.append(
            ("artifacts-triage", ctx["artifacts_triage_dir"], f"{node}-claude-triage")
        )
    trees += [
        (
            f"artifacts-{peer['name']}",
            f"{ctx['artifacts_peer_dir']}/{peer['name']}",
            peer["name"],
        )
        for peer in ctx["artifacts_peer_sources"]
    ]
    health = {
        "path": "/healthz",
        "port": port,
        # A kubelet probe carries the pod IP as Host, which the server's host guard refuses.
        "httpHeaders": [
            {
                "name": "Host",
                "value": f"{ctx['container_item']['hostname']}.local.{ctx['domain']}",
            }
        ],
    }
    container = {
        "name": "artifacts",
        "image": ctx["artifacts_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "env": [
            {"name": "ARTIFACTS_ROOT", "value": "/srv/artifacts"},
            {"name": "ARTIFACTS_PORT", "value": str(port)},
            {
                "name": "ARTIFACTS_ALLOWED_ORIGINS",
                "value": ",".join(ctx["artifacts_allowed_origins"]),
            },
            {"name": "ARTIFACTS_SERVICES_FILE", "value": "/config/known_services.json"},
            {
                "name": "ARTIFACTS_STARS_FILE",
                "value": f"/srv/stars/{ctx['artifacts_stars_name']}",
            },
            {
                "name": "ARTIFACTS_RETENTION_DAYS",
                "value": str(ctx["artifacts_retention_days"]),
            },
            {
                "name": "ARTIFACTS_SWEPT_HOSTS",
                "value": ",".join(ctx["artifacts_swept_hosts"]),
            },
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "securityContext": workload.hardened_security_context(),
        "ports": [{"containerPort": port}],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 3,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 10,
            "periodSeconds": 30,
            "failureThreshold": 3,
        },
        "volumeMounts": [
            {"name": "artifacts-config", "mountPath": "/config", "readOnly": True},
            *(
                {
                    "name": volume,
                    "mountPath": f"/srv/artifacts/{host}",
                    "readOnly": True,
                }
                for volume, _, host in trees
            ),
            # A directory, not the file: a rename onto a single-file bind mount fails with
            # EBUSY. Outside /srv/artifacts, or the index lists it as a host.
            {"name": "artifacts-stars", "mountPath": "/srv/stars"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["artifacts_k8s_cpu_limit"],
            mem_limit=ctx["artifacts_k8s_mem_limit"],
            cpu_request=ctx["artifacts_k8s_cpu_request"],
            mem_request=ctx["artifacts_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "artifacts", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "artifacts"}},
            "template": {
                "metadata": {
                    "labels": {"app": "artifacts", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Artifacts are written 0660 ubuntu:ubuntu, with no other-read. Any
                    # other uid or gid reads an empty index, not a permission error.
                    # best-effort: a read-only viewer over a hostPath loses an eviction race
                    # to every workload that serves state.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                        non_root=True,
                    ),
                    # A hostPath is node-local: unpinned, every mount resolves to an empty
                    # directory and the index reads empty.
                    "nodeSelector": {"kubernetes.io/hostname": node},
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "artifacts-config",
                            "configMap": {"name": "artifacts-server"},
                        },
                        *(_host_dir(volume, path) for volume, path, _ in trees),
                        _host_dir("artifacts-stars", ctx["artifacts_stars_dir"]),
                    ],
                },
            },
        },
    }
