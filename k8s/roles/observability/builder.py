"""observability's manifests: the metrics plane, the Claude Code telemetry stack and their doors.

Every pod template but Prometheus's and Alertmanager's is tier 4, `homelab-best-effort`;
`DECIDED: observability tiers` in this role's CLAUDE.md names the two tier-1 exceptions.
"""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import origin_pull_ca_secret, route_copies

from .builder_lib.grafana import dashboards, grafana, warehouse_datasource
from .builder_lib.metrics import (
    alertmanager,
    alertmanager_read_route,
    alertmanager_secret,
    kube_state_metrics,
    prometheus,
    prometheus_route,
    prometheus_rules,
)
from .builder_lib.telemetry import collector, loki, tempo


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    namespace = ctx["k8s_observability_namespace"]
    entry = ctx["container_item"]
    return {
        # Named to sort first: every other object is namespaced.
        "00-namespace.yaml": namespace_objects(ctx),
        "alertmanager-read-ingressroute.yaml": [alertmanager_read_route(ctx)],
        "alertmanager-secret.yaml": [alertmanager_secret(ctx)],
        "alertmanager.yaml": alertmanager(ctx),
        "collector.yaml": collector(ctx),
        "grafana-dashboards.yaml": dashboards(ctx),
        "grafana-warehouse-datasource-secret.yaml": [warehouse_datasource(ctx)],
        "grafana.yaml": grafana(ctx),
        # The Service is `grafana`, not the entry's `observability`.
        "ingressroute.yaml": edge.ingressroutes(
            ctx,
            "grafana",
            entry["hostname"],
            entry["port"],
            namespace,
            public=ctx["k8s_public_route"],
        ),
        "kube-state-metrics.yaml": kube_state_metrics(ctx),
        "loki.yaml": loki(ctx),
        "middlewares.yaml": route_copies(ctx, namespace, public=True),
        "origin-pull-secret.yaml": [origin_pull_ca_secret(ctx, namespace)],
        "prometheus-ingressroute.yaml": [prometheus_route(ctx)],
        "prometheus-rules.yaml": [prometheus_rules(ctx)],
        "prometheus.yaml": prometheus(ctx),
        "tempo.yaml": tempo(ctx),
    }


def namespace_objects(ctx: Context) -> list[Manifest]:
    """The namespace, and the default requests and limits of a container that sets none.

    The Pod Security Admission labels warn and audit only: four workloads here publish a
    loopback hostPort, so `enforce: baseline` would refuse loki, tempo, prometheus and the
    collector. `k8s_psa_labels` and `k8s_default_limitrange` in k8s/vars.yml hold the rest.
    """
    name = ctx["k8s_observability_namespace"]
    labels, limits = ctx["k8s_psa_labels"], ctx["k8s_default_limitrange"]
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": name,
            **({"labels": dict(sorted(labels.items()))} if labels else {}),
        },
    }
    if not limits:
        return [namespace]
    limit_range = {
        "apiVersion": "v1",
        "kind": "LimitRange",
        "metadata": {"name": "default-container-limits", "namespace": name},
        "spec": {
            "limits": [
                {
                    "type": "Container",
                    "defaultRequest": dict(sorted(limits["defaultRequest"].items())),
                    "default": dict(sorted(limits["default"].items())),
                }
            ]
        },
    }
    return [namespace, limit_range]
