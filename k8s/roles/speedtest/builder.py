"""speedtest's manifests: the speedtest-tracker Deployment, its Service and its routes."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

NAME = "speedtest"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": [
            *edge.default_ingressroutes(ctx),
            # A separate /api/ route: Authelia on the main route would 401 homepage's
            # session-less widget.
            edge.monitoring_route(ctx, "/api/", [ctx["k3s_pod_cidr"]]),
        ],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    entry = ctx["container_item"]
    port = entry["port"]
    container = {
        "name": NAME,
        "image": ctx["speedtest_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set plus NET_BIND_SERVICE for :80.
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only",
            add=[
                "CHOWN",
                "SETUID",
                "SETGID",
                "FOWNER",
                "DAC_OVERRIDE",
                "NET_BIND_SERVICE",
            ],
        ),
        "env": [
            *workload.lsio_env(ctx),
            # APP_URL names the route's only host: Laravel builds redirects and asset URLs
            # from it.
            {
                "name": "APP_URL",
                "value": f"https://{entry.get('hostname', NAME)}.local.{ctx['domain']}",
            },
            # Results are stored in UTC; this is the UI-display timezone only.
            {"name": "DISPLAY_TIMEZONE", "value": ctx["tz"]},
            {"name": "OOKLA_EULA_GDPR", "value": "true"},
            # DECIDED: the schedule stays INTERNAL to the app rather than becoming a k8s
            # CronJob. A CronJob would make a tick visible outside the container, but the internal
            # scheduler is not the flaky part: ticks land on :00 at 05/11/17/23 UTC, and the only
            # miss coincided with a pod reschedule. A CronJob would move the transcript, not the
            # reliability, and it cannot write into the app's own results table without
            # reimplementing the Ookla run.
            # Revisit if a miss ever occurs without a pod restart beside it.
            {"name": "SPEEDTEST_SCHEDULE", "value": "0 */6 * * *"},
            # Pinned: auto-select is bimodal by server drawn, ~910 Mbps on 41671 and ~12.8 Mbps
            # elsewhere.
            # Re-verify against auto-select: a past pin degraded; the monitor-bridge 100 Mbps floor
            # flags it.
            {"name": "SPEEDTEST_SERVERS", "value": "41671"},
            {"name": "PRUNE_RESULTS_OLDER_THAN", "value": "30"},
        ],
        "envFrom": [{"secretRef": {"name": NAME}}],
        "volumeMounts": [{"name": "speedtest-config", "mountPath": "/config"}],
        "readinessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["speedtest_k8s_cpu_limit"],
            mem_limit=ctx["speedtest_k8s_mem_limit"],
            cpu_request=ctx["speedtest_k8s_cpu_request"],
            mem_request=ctx["speedtest_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: the RWO PVC on single-replica Longhorn deadlocks a rolling update.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    # No fsGroup: this LSIO image chowns /config itself, and fsGroup would
                    # fight it.
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "speedtest-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["speedtest_k8s_claim"]
                            },
                        }
                    ],
                },
            },
        },
    }
