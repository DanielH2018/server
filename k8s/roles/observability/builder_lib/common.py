"""The shapes observability's workloads share: metadata, ConfigMaps, checksums, RBAC and doors."""

import hashlib
import textwrap
from collections.abc import Sequence

from renderer.builders import edge, workload
from renderer.builders.payload import public_payload
from renderer.builders.role import Context, Manifest

RBAC = "rbac.authorization.k8s.io"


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


def _block(text: str) -> str:
    """`text` as the body of a `|` block scalar under a ConfigMap `data` key."""
    return textwrap.indent(text, "    ")


def _checksum(body: str) -> Manifest:
    """The pod template annotation that rolls one workload when its own ConfigMap changes.

    The role sets `manifests_rollout: ''`, so without it a config edit reaches the ConfigMap
    and never the pod. See this role's CLAUDE.md, `## One config change, one restart`.

    Args:
        body: The ConfigMap's `data` as YAML text: each key's `_block`, under its own key
            line when the ConfigMap holds more than one key.
    """
    return {"checksum/config": hashlib.sha1(body.encode()).hexdigest()}


def _workload(
    ctx: Context,
    kind: str,
    name: str,
    pod: Manifest,
    strategy: str | None = None,
    annotations: Manifest | None = None,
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
                    **({"annotations": annotations} if annotations else {}),
                    "labels": {"app": name, "netpol-baseline": "enforced"},
                },
                "spec": pod,
            },
        },
    }


def _probe(
    path: str, port: int | str, delay: int, period: int, **more: int
) -> Manifest:
    return {
        "httpGet": {"path": path, "port": port},
        "initialDelaySeconds": delay,
        "periodSeconds": period,
        **more,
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


def _rbac(ctx: Context, name: str, rules: list[Manifest]) -> list[Manifest]:
    """A ServiceAccount whose token mounts, and its cluster-wide read grant."""
    namespace = ctx["k8s_observability_namespace"]
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": _metadata(ctx, name),
            "automountServiceAccountToken": True,
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": name},
            "rules": rules,
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": name},
            "roleRef": {"apiGroup": RBAC, "kind": "ClusterRole", "name": name},
            "subjects": [
                {"kind": "ServiceAccount", "name": name, "namespace": namespace}
            ],
        },
    ]


def _lan_door(ctx: Context, name: str, match: str, service: str, port: int) -> Manifest:
    """A `.local.` route with no Authelia, which ignores `k8s_public_route`.

    Args:
        ctx: The role's render context.
        name: The route's name.
        match: The whole rule. It names its clients as OR'd `ClientIP` matchers: the
            multi-argument form fails rule parsing and the router vanishes.
        service: The Service the route reaches.
        port: The Service port.
    """
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": _metadata(ctx, name),
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": match,
                    "middlewares": [{"name": "rate-limit"}],
                    "services": [{"name": service, "port": port}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }
