"""code-server's manifests: the Deployment, and its entry's Service and routes."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

CONFIG = "code-server-config"
WORKSPACE = "code-server-workspace"
RUN = "code-server-run"
TMP = "code-server-tmp"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    image = workload.built_image(ctx, "code-server")
    health = {"path": "/healthz/", "port": ctx["container_item"]["port"]}
    # The main container mounts these by subPath, so they must exist and belong to the pod uid.
    folders = "/keep/workspace /keep/ssh /keep/config"
    seed = {
        "name": "seed-workspace-claim",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "/bin/sh",
            "-c",
            f"set -eu\nmkdir -p {folders}\nchown {ctx['puid']}:{ctx['pgid']} {folders}\n",
        ],
        "securityContext": {
            "runAsUser": 0,
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {
                "drop": ["ALL"],
                # A fresh claim's root is root:root and may later be the pod uid's:
                # DAC_OVERRIDE to create in it, CHOWN to hand the folders over. Root without
                # DAC_OVERRIDE is weaker than the pod uid.
                "add": ["CHOWN", "DAC_OVERRIDE", "FOWNER"],
            },
        },
        "volumeMounts": [{"name": WORKSPACE, "mountPath": "/keep"}],
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="128Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    container = {
        "name": "code-server",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": health["port"]}],
        # s6/DOCKER_MODS init chmods files it doesn't own; without FOWNER that EPERMs and
        # .ssh stays world-readable 0755.
        #
        # Read-only root: the LSIO init detects it and skips every write outside /config, /run
        # and /tmp, PUID/PGID's usermod included, which the image bakes in instead.
        #
        # KILL lets root's s6 signal abc: without it the pod runs out its whole grace.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL"],
        ),
        "env": [
            # Still read on a read-only root: init-code-server chowns all of /config whenever
            # .profile's owner differs from PUID, which defaults to 911.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
            {
                "name": "EXTENSIONS_GALLERY",
                "value": '{"serviceUrl": "https://open-vsx.org/vscode/gallery", '
                '"itemUrl": "https://open-vsx.org/vscode/item"}',
            },
        ],
        "envFrom": [{"secretRef": {"name": "code-server-env"}}],
        "volumeMounts": [
            {"name": CONFIG, "mountPath": "/config"},
            # Each path must exist in the claim, which the init container guarantees.
            *(
                {"name": WORKSPACE, "mountPath": f"/config/{path}", "subPath": sub}
                for path, sub in [
                    ("workspace", "workspace"),
                    (".ssh", "ssh"),
                    (".config", "config"),
                ]
            ),
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        # First boot runs 10-extensions.sh before the listener comes up: allow up to 5 min
        # before liveness takes over.
        "startupProbe": {
            "httpGet": health,
            "periodSeconds": 10,
            "failureThreshold": 30,
        },
        "readinessProbe": {"httpGet": health, "periodSeconds": 10},
        "livenessProbe": {"httpGet": health, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit=ctx["code_server_k8s_cpu_limit"],
            mem_limit=ctx["code_server_k8s_mem_limit"],
            cpu_request=ctx["code_server_k8s_cpu_request"],
            mem_request=ctx["code_server_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "code-server", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # RWO config PVC: a rolling update deadlocks on the
            # volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "code-server"}},
            "template": {
                "metadata": {
                    "labels": {"app": "code-server", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No fsGroup: the LSIO image chowns /config itself on startup.
                    **workload.pod_shell("homelab-best-effort"),
                    # Pinned to daniel-box. The pre-pull Job copies this placement, so the
                    # image is pulled onto the node the pod runs on.
                    **workload.node_affinity_required(ctx["k8s_primary_node"]),
                    "initContainers": [seed],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": CONFIG,
                            "persistentVolumeClaim": {
                                "claimName": ctx["code_server_k8s_claim"]
                            },
                        },
                        {
                            "name": WORKSPACE,
                            "persistentVolumeClaim": {
                                "claimName": ctx["code_server_k8s_workspace_claim"]
                            },
                        },
                        # Memory because s6 expects a tmpfs at /run; it counts against the
                        # memory limit. kubelet makes it root-owned, which keeps the LSIO
                        # init out of its non-root mode.
                        {
                            "name": RUN,
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        # On disk: VS Code's server, node and the terminal's tools write here.
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }
