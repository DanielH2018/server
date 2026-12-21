"""jupyterlab's manifests: its Deployment, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

NAME = "jupyterlab"
WORK = "jupyterlab-work"
TMP = "jupyterlab-tmp"
STRIP_AUTHORIZATION = "jupyterlab-strip-authorization"
# The image's notebook tree: `git/` holds the notebooks from files/notebooks/, read-only in the
# image, and `work/` is the claim.
ROOT = "/home/notebook"
# Jupyter's login token, made once and kept on the claim. It reaches Jupyter only through
# JUPYTER_TOKEN: a token Jupyter generates itself is printed to the log.
TOKEN = f"{ROOT}/work/.jupyter/token"


def start_script(port: int) -> str:
    return f"""\
set -eu
umask 077
if [ ! -s {TOKEN} ]; then
  mkdir -p {ROOT}/work/.jupyter
  python -c 'import secrets; print(secrets.token_hex(32))' > {TOKEN}
fi
JUPYTER_TOKEN="$(cat {TOKEN})"
export JUPYTER_TOKEN
exec jupyter lab --ip=0.0.0.0 --port={port} --no-browser \\
  --ServerApp.root_dir={ROOT} --ServerApp.allow_remote_access=True
"""


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, pre_auth_middlewares=[STRIP_AUTHORIZATION]
        ),
        "middleware.yaml": [strip_authorization(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def strip_authorization(ctx: Context) -> Manifest:
    """The Middleware that deletes `Authorization` before Authelia's forward-auth reads it.

    JupyterLab's front end sends `Authorization: token <t>` on every API call, and the
    forward-auth answers 401 for a scheme it does not know. Jupyter still authenticates the
    browser by the cookie its login page set, with the `_xsrf` cookie guarding writes.
    """
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        "metadata": {"name": STRIP_AUTHORIZATION, "namespace": ctx["k8s_namespace"]},
        # An empty value deletes the header.
        "spec": {"headers": {"customRequestHeaders": {"Authorization": ""}}},
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["jupyterlab_k8s_uid"]
    # `/api` answers without a session, so the probes need no token.
    api = {"path": "/api", "port": port}
    container = {
        "name": NAME,
        "image": workload.built_image(ctx, "jupyterlab"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", start_script(port)],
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
