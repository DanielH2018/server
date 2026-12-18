"""jupyterlab's manifests: its Deployment, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

NAME = "jupyterlab"
WORK = "jupyterlab-work"
TMP = "jupyterlab-tmp"
# The image's notebook tree: `git/` holds the notebooks from files/notebooks/, read-only in the
# image, and `work/` is the claim.
ROOT = "/home/notebook"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["jupyterlab_k8s_uid"]
    # `/api` answers without a session, so the probes need no token.
    api = {"path": "/api", "port": port}
    container = {
        "name": NAME,
        "image": ctx["jupyterlab_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        # Authelia's two_factor route is the only gate, so Jupyter's own token is off.
        "command": [
            "jupyter",
            "lab",
            "--ip=0.0.0.0",
            f"--port={port}",
            "--no-browser",
            f"--ServerApp.root_dir={ROOT}",
            "--IdentityProvider.token=",
            "--ServerApp.allow_remote_access=True",
        ],
        "ports": [{"containerPort": port}],
        "env": [
            # Jupyter's settings, workspaces and the kernel's history live on the claim.
            {"name": "HOME", "value": f"{ROOT}/work"},
            # psycopg and libpq read these, so a notebook connects with `psycopg.connect()`.
            {"name": "PGHOST", "value": "sports-db"},
            {"name": "PGPORT", "value": "5432"},
            {"name": "PGDATABASE", "value": "sports"},
            {"name": "PGUSER", "value": "sports_reader"},
            workload.secret_env("PGPASSWORD", NAME, "PGPASSWORD"),
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": WORK, "mountPath": f"{ROOT}/work"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "startupProbe": {"httpGet": api, "periodSeconds": 5, "failureThreshold": 24},
        "readinessProbe": {"httpGet": api, "periodSeconds": 10},
        "livenessProbe": {"httpGet": api, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit=ctx["jupyterlab_k8s_cpu_limit"],
            mem_limit=ctx["jupyterlab_k8s_mem_limit"],
            cpu_request=ctx["jupyterlab_k8s_cpu_request"],
            mem_request=ctx["jupyterlab_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # RWO claim on single-replica Longhorn: a rolling update deadlocks on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    **workload.node_affinity_preference(ctx["jupyterlab_k8s_node"]),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": WORK,
                            "persistentVolumeClaim": {
                                "claimName": ctx["jupyterlab_k8s_claim"]
                            },
                        },
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }
