"""A k8s Service's ClusterIP and DNS name, for a caller that reaches the Service directly.

`probe.py arr` and `postflight.py` bypass Traefik and Authelia this way, because the API paths they
read have no bypass rule. `health_kubectl.py` holds the argument builders that run no command.
"""

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability

from lib.kubectl import DEFAULT_CLUSTER, kubectl


def k8s_service_ip_args(service: str, namespace: str) -> list[str]:
    """The kubectl arguments for a Service's ClusterIP.

    For apps (arr) that must be reached directly rather than through k8s_endpoint.
    """
    return [
        "-n",
        namespace,
        "get",
        "service",
        service,
        "-o",
        "jsonpath={.spec.clusterIP}",
    ]


def resolve_service_ip(name: str, cluster: str = DEFAULT_CLUSTER) -> str:
    """A workload's k8s Service ClusterIP.

    A ClusterIP is stable across pod restarts and redeploys. Callers reach the
    Service directly rather than through k8s_endpoint, which would put Traefik and Authelia
    in front of an API path that has no bypass rule.
    """
    ns = core.k8s_namespace()
    out = kubectl(cluster, *k8s_service_ip_args(name, ns))
    if out.returncode != 0:
        raise observability.Unreadable(
            f"kubectl get service {name} failed: {out.stderr.strip()}"
        )
    ip = out.stdout.strip()
    if not ip:
        raise SystemExit(f"{name} has no ClusterIP (does the Service exist?)")
    return ip


def service_name_pin(name: str, port: int, ip: str) -> tuple[str, str]:
    """A Service's cluster DNS name, and a curl `--resolve` pin that sends it to `ip`.

    A request to the bare ClusterIP carries the IP as its Host header, which an app with a
    host allowlist (the *arr apps' Allowed Hosts) answers with a 400. The pin keeps the
    direct ClusterIP hop while the Host names the Service, as an in-cluster caller's does.

    Returns:
        (host, pin): the name to put in the URL, and the `host:port:ip` pin for curl.
    """
    host = f"{name}.{core.k8s_namespace()}.svc.cluster.local"
    return host, f"{host}:{port}:{ip}"
