"""autofix-bridge's manifests: its modules' ConfigMap, the Deployment and the checks Service."""

from pathlib import Path

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port

NAME = "autofix-bridge"
SCRIPT = "autofix-bridge-script"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    port = metrics_port(ctx["services"], NAME)
    return {
        "deployment.yaml": [deployment(ctx, port)],
        "script-configmap.yaml": [script_configmap(ctx)],
        "service.yaml": [edge.service(ctx, NAME, port, port_name="checks")],
    }


def script_configmap(ctx: Context) -> Manifest:
    """The bridge's Python modules, one flat key per `autofix_bridge_modules` entry.

    The Deployment mounts each key back at its entry's `path` under /app. The ConfigMap is
    one of the role's manifests, so the renderer's `checksum/restart` hashes it into the pod
    template. Each key holds its source file's text, ending in one newline.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": SCRIPT, "namespace": ctx["k8s_namespace"]},
        "data": {
            module["name"]: Path(module["src"]).read_text().rstrip() + "\n"
            for module in ctx["autofix_bridge_modules"]
        },
    }


def deployment(ctx: Context, port: int) -> Manifest:
    namespace = ctx["k8s_namespace"]
    container = {
        "name": NAME,
        "image": ctx["autofix_bridge_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/autofix.py"],
        "ports": [{"name": "checks", "containerPort": port}],
        "securityContext": workload.hardened_security_context(),
        # A number as a string belongs here, never in the Secret: Flux's typed patch reads a
        # Secret's "300" back as a number and refuses it.
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {"name": "PYTHONUNBUFFERED", "value": "1"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            {"name": "INTERVAL", "value": "300"},
            {"name": "CHECK_EXPORTER_PORT", "value": str(port)},
            # LIVE remediation: this role's CLAUDE.md autonomous-role contract governs any
            # change.
            {"name": "DRY_RUN", "value": "false"},
            {"name": "GRACE_CYCLES", "value": "3"},
            {"name": "MAX_ACTIONS_PER_CYCLE", "value": "5"},
            {"name": "BACKLOG_INTERVAL", "value": "21600"},
            {"name": "BACKLOG_BATCH", "value": "10"},
            {
                "name": "DANGEROUS_MSG_PATTERNS",
                "value": "executable file with extension,potentially dangerous,sample",
            },
            *(
                {
                    "name": f"{app.upper()}_URL",
                    "value": f"http://{service}.{namespace}.svc.cluster.local:{app_port}",
                }
                for app, service, app_port in [
                    ("sonarr", "sonarr", 8989),
                    ("radarr", "radarr", 7878),
                    ("lidarr", "lidarr", 8686),
                    ("qbt", "qbittorrent", 8080),
                ]
            ),
        ],
        "envFrom": [{"secretRef": {"name": "autofix-bridge-env"}}],
        # autofix.py touches /tmp/heartbeat after every completed cycle; a stale mtime means
        # the loop hung.
        "livenessProbe": {
            "exec": {
                "command": [
                    "python3",
                    "-c",
                    "import os,sys,time; sys.exit(0 if "
                    "time.time()-os.stat('/tmp/heartbeat').st_mtime<1000 else 1)",
                ]
            },
            "initialDelaySeconds": 120,
            "periodSeconds": 60,
            "failureThreshold": 3,
        },
        "volumeMounts": [
            {"name": SCRIPT, "mountPath": "/app", "readOnly": True},
            {"name": "autofix-bridge-tmp", "mountPath": "/tmp"},
        ],
        # 1 core, not 100m: a periodic poller's sub-second burst exhausts a 100m quota while
        # the average reads near zero.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="64Mi", cpu_request="20m", mem_request="32Mi"
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": namespace},
        "spec": {
            # One remediation actor: candidate-grace streaks are in-process, and two pods
            # could act on one item.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        non_root=True,
                    ),
                    # Off daniel-server: its drain and cold boot must not take the
                    # remediation loop down.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    "containers": [container],
                    "volumes": [
                        {
                            "name": SCRIPT,
                            "configMap": {
                                "name": SCRIPT,
                                "items": [
                                    {"key": module["name"], "path": module["path"]}
                                    for module in ctx["autofix_bridge_modules"]
                                ],
                            },
                        },
                        {"name": "autofix-bridge-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
