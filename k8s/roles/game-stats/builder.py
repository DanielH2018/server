"""game-stats's manifests: the valheim-stats exporter, its script and its metrics Service."""

from renderer.builders import edge, workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    port = metrics_port(ctx["services"], "valheim-stats")
    return {
        "configmap-valheim.yaml": [configmap(ctx)],
        "deployment-valheim.yaml": [deployment(ctx, port)],
        "service-valheim.yaml": [
            edge.service(ctx, "valheim-stats", port, port_name="metrics")
        ],
    }


def configmap(ctx: Context) -> Manifest:
    # A directly-invoked script gets only its own directory on `sys.path`, so
    # `import stats_lib` resolves only because both keys sit here.
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "valheim-stats-script", "namespace": ctx["k8s_namespace"]},
        "data": role_scripts(ctx, "files/valheim_stats.py"),
    }


def deployment(ctx: Context, port: int) -> Manifest:
    namespace = ctx["k8s_namespace"]
    # /healthz is 503 until the first successful poll and whenever the last one is older
    # than HEALTH_MAX_AGE. A failing liveness recreates the pod and feeds the crash-loop
    # alert arm.
    health = {"path": "/healthz", "port": port}
    container = {
        "name": "valheim-stats",
        # DECIDED: stock python, and the five hand-written Prometheus exporters (this role's
        # stats_lib.py, gpu_exporter.py, scripts/lib/check_exporter.py, monitor-bridge's
        # deploy_pipeline.py and verdict_export.py) keep their stdlib exposition rather than
        # prometheus_client. The library removes about 75 net lines across them, but it needs one
        # built image that six pods share (crowdsec and autofix-bridge ship check_exporter.py),
        # and `images.py:role_tags` hands a role only the images it builds. That costs a
        # render-contract change, a Dockerfile and a uv.lock pin test, more than it removes.
        # Revisit only when a second reason needs a shared built image.
        "image": ctx["k8s_python_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/valheim_stats.py"],
        "securityContext": workload.hardened_security_context(),
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {"name": "PYTHONUNBUFFERED", "value": "1"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            {
                "name": "LOKI_URL",
                "value": f"http://loki-homelab.{namespace}.svc.cluster.local:3100",
            },
            {"name": "LOKI_QUERY", "value": '{container="valheim"}'},
            {"name": "POLL_INTERVAL", "value": "20"},
            {"name": "METRICS_PORT", "value": str(port)},
            {"name": "DB_PATH", "value": "/data/stats.db"},
            # Keeps the first-run query under Loki's ~30d max_query_length. There is no
            # Valheim history to find in that window, so this is a ceiling, not an
            # expectation.
            {"name": "BACKFILL_DAYS", "value": "28"},
        ],
        "ports": [{"containerPort": port}],
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 45,
            "periodSeconds": 30,
            "failureThreshold": 3,
        },
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "volumeMounts": [
            {"name": "valheim-stats-data", "mountPath": "/data"},
            {"name": "valheim-stats-script", "mountPath": "/app", "readOnly": True},
            {"name": "valheim-stats-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="128Mi", cpu_request="50m", mem_request="32Mi"
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "valheim-stats", "namespace": namespace},
        "spec": {
            # A ReadWriteOnce claim: two pods cannot both mount /data during a rolling
            # update.
            **workload.spec_shell("Recreate"),
            # No `replicas`. deploy.local's Games panel starts and stops this exporter with
            # the valheim server (ADR-0033), because it tails a console that only exists
            # while the server runs.
            "selector": {"matchLabels": {"app": "valheim-stats"}},
            "template": {
                "metadata": {
                    "labels": {"app": "valheim-stats", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # fsGroup, because nothing was seeded into this claim. An empty
                    # Longhorn volume mounts root:root, so the first sqlite3.connect()
                    # fails with "unable to open database file" and the pod crash-loops.
                    # fsGroup makes the kubelet chown the volume to this group at mount.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                        non_root=True,
                    ),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "valheim-stats-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["game_stats_valheim_claim"]
                            },
                        },
                        {
                            "name": "valheim-stats-script",
                            "configMap": {"name": "valheim-stats-script"},
                        },
                        {"name": "valheim-stats-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
