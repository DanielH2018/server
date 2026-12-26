"""observability's manifests: the metrics plane, the Claude Code telemetry stack and their doors.

Every pod template but Prometheus's and Alertmanager's is tier 4, `homelab-best-effort`;
`DECIDED: observability tiers` in this role's CLAUDE.md names the two tier-1 exceptions.
"""

from renderer.builders import edge
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import origin_pull_ca_secret, route_copies
from renderer.renderer_lib.digest8 import digest8
from renderer.renderer_lib.digest_job import (
    NOBODY,
    SERVICE_ACCOUNT_CA,
    VERIFY_KIND,
    named_job,
    script_configmap,
    script_container,
)

from .builder_lib.grafana import (
    POSTGRES_DATASOURCES,
    dashboards,
    grafana,
    postgres_datasource,
)
from .builder_lib.metrics import (
    alertmanager,
    alertmanager_read_route,
    alertmanager_secret,
    config_marker,
    kube_state_metrics,
    prometheus,
    prometheus_route,
    prometheus_rules,
)
from .builder_lib.telemetry import collector, loki, tempo


# The entry's `port` is Grafana's, whose Service `grafana.yaml` holds.
OMITTED_DEFAULTS = ["service.yaml"]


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
        **{
            f"grafana-{name}-datasource-secret.yaml": [postgres_datasource(ctx, name)]
            for name in POSTGRES_DATASOURCES
        },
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


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`observability-verify`: prove the collector stays on loopback and the config loaded.

    The Job's spec carries a digest of the rendered `collector.yaml` and the config's marker, so
    an edit to either renames the Job and Flux runs it again. The pod dials the API server,
    which no NetworkPolicy fences, and Prometheus, which the observability baseline admits it
    to. Its one grant is `get` on the `otel-collector` DaemonSet.
    """
    name = "observability-verify"
    namespace = ctx["k8s_observability_namespace"]
    script = "observability_verify.py"
    configmap = script_configmap(
        namespace,
        name,
        role_scripts(ctx, f"files/{script}"),
    )
    env = [
        {"name": "OTLP_NAMESPACE", "value": namespace},
        {"name": "OTLP_DAEMONSET", "value": "otel-collector"},
        {"name": "OTLP_HOST_IP", "value": ctx["observability_otlp_host_ip"]},
        {
            "name": "OBSERVABILITY_RENDER_DIGEST8",
            "value": digest8(ctx["manifests_documents"]["collector.yaml"]),
        },
        {"name": "PROMETHEUS_URL", "value": f"http://prometheus.{namespace}.svc:9090"},
        {
            "name": "PROMETHEUS_CONFIG_MARKER",
            "value": config_marker(ctx["manifests_documents"]["prometheus.yaml"]),
        },
        # The API server's certificate is signed by the cluster CA the token mount carries.
        {"name": "SSL_CERT_FILE", "value": SERVICE_ACCOUNT_CA},
    ]
    spec = {
        # A flaky check fails rather than passing on a retry.
        "backoffLimit": 0,
        # Above the script's `RELOAD_WAIT_SECONDS`, and below the 600s
        # `k8s_roles.ROLLOUT_TIMEOUT_DEFAULT` every `<tag>-verify` Kustomization takes.
        "activeDeadlineSeconds": 420,
        "template": {
            "metadata": {"labels": {"app": name}},
            "spec": {
                "serviceAccountName": name,
                # The Job reads the DaemonSet through the API, so its pod mounts the token.
                "automountServiceAccountToken": True,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": NOBODY,
                "containers": [script_container(ctx, "verify", "/verify", script, env)],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": configmap["metadata"]["name"]},
                    }
                ],
            },
        },
    }
    meta = {"name": name, "namespace": namespace}
    rbac = [
        # The account mounts no token by default; the Job's pod opts in, because it is the
        # only pod that runs as this account.
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": dict(meta),
            "automountServiceAccountToken": False,
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": dict(meta),
            "rules": [
                {
                    "apiGroups": ["apps"],
                    "resources": ["daemonsets"],
                    "resourceNames": ["otel-collector"],
                    "verbs": ["get"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": dict(meta),
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": name,
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": name, "namespace": namespace}
            ],
        },
    ]
    return {
        "job.yaml": [configmap, named_job(namespace, name, spec, VERIFY_KIND)],
        "rbac.yaml": rbac,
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
