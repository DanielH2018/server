"""The shapes observability's workloads share: metadata, ConfigMaps and doors."""

from collections.abc import Sequence

from renderer.builders import edge, workload
from renderer.builders.payload import public_payload
from renderer.builders.role import Context, Manifest


def _metadata(ctx: Context, name: str) -> Manifest:
    return {"name": name, "namespace": ctx["k8s_observability_namespace"]}


def _config(ctx: Context, template: str) -> str:
    return public_payload(ctx, f"config/{template}").rstrip("\n") + "\n"


def _configmap(ctx: Context, name: str, data: dict[str, str]) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx, name),
        "data": data,
    }


def _workload(
    ctx: Context,
    kind: str,
    name: str,
    pod: Manifest,
    strategy: str | None = None,
) -> Manifest:
    """A single-replica Deployment, or a DaemonSet when `strategy` is None."""
    return {
        "apiVersion": "apps/v1",
        "kind": kind,
        "metadata": _metadata(ctx, name),
        "spec": {
            **({**workload.spec_shell(strategy), "replicas": 1} if strategy else {}),
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {
                    "labels": {"app": name},
                },
                "spec": pod,
            },
        },
    }


def _pinned_service(
    ctx: Context, name: str, cluster_ip: str, ports: Sequence[int | tuple[str, int]]
) -> Manifest:
    """A Service on a pinned ClusterIP, which host-side query tools carry as a constant."""
    named = [("http", port) if isinstance(port, int) else port for port in ports]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _metadata(ctx, name),
        "spec": {
            "clusterIP": cluster_ip,
            "selector": {"app": name},
            "ports": [
                {"name": port_name, "port": port, "targetPort": port}
                for port_name, port in named
            ],
        },
    }


def _lan_door(
    ctx: Context,
    name: str,
    match: str,
    service: str,
    port: int,
    rate_limit: str = "rate-limit",
) -> Manifest:
    """A `.local.` route with no Authelia, which ignores `k8s_public_route`.

    Args:
        ctx: The role's render context.
        name: The route's name.
        match: The whole rule. It names its clients as OR'd `ClientIP` matchers: the
            multi-argument form fails rule parsing and the router vanishes.
        service: The Service the route reaches, through its alias in `k8s_namespace`.
        port: The Service port.
        rate_limit: The profile that limits each client.
    """
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": match,
                    "middlewares": [{"name": rate_limit}, {"name": "session-strip"}],
                    "services": [{"name": service, "port": port}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }
