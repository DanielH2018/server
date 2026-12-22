"""monitor-bridge's manifests: one ConfigMap per module, the Deployment and the scrape Service."""

from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.role_files import repo_file_path
from renderer.builders import edge, workload
from renderer.builders.payload import public_payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port
from renderer.template_filters.service_tier import tier_priority_class

NAME = "monitor-bridge"
CREDENTIALS = "monitor-bridge-credentials"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    checks_port = metrics_port(ctx["services"], NAME)
    return {
        "deployment.yaml": [deployment(ctx, checks_port)],
        "script-configmap.yaml": script_configmaps(ctx),
        # Scrape targets only: `metrics` is the deploy-pipeline exporter, `checks` the check
        # exporter.
        "service.yaml": [
            edge.service(
                ctx,
                NAME,
                ctx["monitor_bridge_deploy_pipeline_port"],
                port_name="metrics",
                extra_ports=[{"name": "checks", "port": checks_port}],
            )
        ],
    }


def _modules(ctx: Context) -> list[str]:
    """Each module the pod runs, as its path under /app: the role's own, then `scripts/`'s."""
    return [*ctx["monitor_bridge_modules"], *ctx["monitor_bridge_script_modules"]]


def _configmap_name(module: str) -> str:
    return "monitor-bridge-script-" + module[:-3].replace("/", "-").replace("_", "-")


def _key(module: str) -> str:
    """The module's ConfigMap key, which is flat because a key cannot contain `/`."""
    return module.replace("/", "_")


def script_configmaps(ctx: Context) -> list[Manifest]:
    """The bridge's Python modules, one ConfigMap per module, each under its flat key.

    The Deployment's projected `monitor-bridge-script` volume mounts every one back at its
    path under /app. The renderer's `checksum/restart` hashes every ConfigMap that volume
    names, so a module edit rolls the pod.
    `scripts/renderer/tests/manifests/test_renderer_monitor_bridge_script.py` holds that.

    One per module, not one for all: a client-side apply copies each object into a
    `last-applied-configuration` annotation capped at 262144 bytes. The modules total about
    700 KB as JSON and the largest package about 200 KB, so neither one ConfigMap nor one
    per package stays clear of the cap as the bridge grows. One module stays far under it,
    because a Python file holds at most 1,000 lines. The renderer test holds every one under
    half the cap.

    Each key holds its source file's text, ending in one newline. The text is never
    rendered, so the PromQL braces in the modules reach the pod as written. A
    `monitor_bridge_script_modules` entry is read from `scripts/`, and ships the same way.
    """
    role_dir = Path(ctx["role_path"])

    def source(module: str) -> str:
        if module in ctx["monitor_bridge_modules"]:
            return role_file(ctx, f"files/{module}")
        return repo_file_path(role_dir, f"scripts/{module}").read_text().rstrip()

    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": _configmap_name(module),
                "namespace": ctx["k8s_namespace"],
            },
            "data": {_key(module): source(module) + "\n"},
        }
        for module in _modules(ctx)
    ]


def deployment(ctx: Context, checks_port: int) -> Manifest:
    env = as_object(
        yaml_fast.safe_load(public_payload(ctx, "config/env.yaml.j2")),
        "config/env.yaml.j2",
    )
    (credentials,) = (s for s in ctx["render_secrets"] if s["name"] == CREDENTIALS)
    container = {
        "name": NAME,
        "image": ctx["monitor_bridge_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/cli.py"],
        "ports": [
            {
                "name": "metrics",
                "containerPort": ctx["monitor_bridge_deploy_pipeline_port"],
            },
            {"name": "checks", "containerPort": checks_port},
        ],
        "securityContext": workload.hardened_security_context(),
        # A number as a string stays out of the Secret: Flux's typed patch reads a Secret's
        # "300" as a number.
        "env": [{"name": name, "value": env[name]} for name in sorted(env)],
        "envFrom": [{"secretRef": {"name": "monitor-bridge-env"}}],
        # cli.py touches /tmp/heartbeat each cycle; a stale mtime means the loop hung.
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
            {"name": "monitor-bridge-script", "mountPath": "/app", "readOnly": True},
            {
                "name": CREDENTIALS,
                "mountPath": "/etc/bridge-credentials",
                "readOnly": True,
            },
            {"name": "monitor-bridge-tmp", "mountPath": "/tmp"},
        ],
        # 1 core, not 200m: a burst-shaped poller throttles at the lower limit.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="96Mi", cpu_request="20m", mem_request="32Mi"
        ),
    }
    volumes = [
        # `items` puts each module's flat key back at its path.
        {
            "name": "monitor-bridge-script",
            "projected": {
                "sources": [
                    {
                        "configMap": {
                            "name": _configmap_name(module),
                            "items": [{"key": _key(module), "path": module}],
                        }
                    }
                    for module in _modules(ctx)
                ]
            },
        },
        # Every key of the declared Secret, each a file under /etc/bridge-credentials. Not
        # monitor-bridge-env: envFrom injects every key of that Secret as an env var.
        {
            "name": CREDENTIALS,
            "secret": {
                "secretName": CREDENTIALS,
                "defaultMode": 0o440,
                "items": [
                    {"key": key, "path": key} for key in credentials["string_data"]
                ],
            },
        },
        {"name": "monitor-bridge-tmp", "emptyDir": {}},
    ]
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # One evaluator at a time: streak state is in-process, and two pods would
            # interleave contradictory verdicts.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    # Without fsGroup the root-owned 0440 credential files are unreadable
                    # to the non-root uid and file-mounted checks self-disable.
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], NAME),
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                        non_root=True,
                    ),
                    # Pinned off daniel-server, so its drain never takes alerting down.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    "containers": [container],
                    "volumes": volumes,
                },
            },
        },
    }
