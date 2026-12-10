"""ical-proxy's manifests: its Deployment, the Service of its entry and its one guarded route."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        # The route's ClientIP guard admits monitor-bridge's address alone, so the
        # unauthenticated private feeds are LAN-only by construction.
        #
        # DECIDED 2026-08-24: the `extra_client_cidrs=['10.42.0.0/16']` that used to be here
        # is GONE, and the two callers that needed it now use in-cluster Service DNS instead.
        #
        # That CIDR is the whole pod network, so admitting it dissolved the very isolation
        # this route claims to provide. "Only homepage could read the unauthenticated private
        # feeds" became "any pod can": a GET of /calendar1.ics from a source matching only
        # the pod-CIDR clause returns 200 with the private calendar.
        #
        # A NetworkPolicy cannot substitute for this. baseline-ingress admits `app=traefik`
        # on all ports and the traefik policy's first ingress rule has no `from:`, so every
        # pod may reach Traefik, and traffic arriving through this route carries Traefik's
        # identity regardless of who sent it. The route guard IS the control here.
        #
        # Narrowing the path was the other obvious fix and buys nothing: this app serves only
        # /calendar{1,2,4}.ics, so every path the route matches is the sensitive content. Its
        # /health route needs no edge exposure, because only blackbox-exporter reads it,
        # in-cluster.
        #
        # So the pod callers use ClusterIP, where the pod-level NetworkPolicy can actually
        # distinguish them:
        #   - homepage's widgets      -> k8s/roles/homepage/templates/config/services.yaml.j2
        #   - blackbox-exporter probe -> the `blackbox-extra` job in the observability role
        # The cost is that the probe does not exercise the Traefik route, only the app.
        # Accepted: nothing reaches this service through the edge any more, so an edge break
        # for ical-proxy has no consumer to affect.
        "ingressroute.yaml": [edge.monitoring_route(ctx, "/calendar")],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = {"port": 5000}
    container = {
        "name": "ical-proxy",
        "image": ctx["ical_proxy_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": 5000}],
        "env": [
            {"name": "REFRESH_INTERVAL", "value": "900"},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        "envFrom": [{"secretRef": {"name": "ical-proxy-env"}}],
        # The uid is pinned: `runAsNonRoot` alone makes the kubelet REFUSE an image that
        # names its user.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "volumeMounts": [{"name": "ical-proxy-tmp", "mountPath": "/tmp"}],
        "readinessProbe": {
            "tcpSocket": port,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": port,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["ical_proxy_k8s_cpu_limit"],
            mem_limit=ctx["ical_proxy_k8s_mem_limit"],
            cpu_request=ctx["ical_proxy_k8s_cpu_request"],
            mem_request=ctx["ical_proxy_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "ical-proxy", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "ical-proxy"}},
            "template": {
                "metadata": {
                    "annotations": {"homelab/d7-red-proof": "2026-11-02-green"},
                    "labels": {"app": "ical-proxy", "netpol-baseline": "enforced"},
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [{"name": "ical-proxy-tmp", "emptyDir": {}}],
                },
            },
        },
    }
