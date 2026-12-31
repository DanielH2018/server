"""The host wait's Prometheus transport: one instant query, loopback first, then the ClusterIP.

`host_wait` and `host_published` read the hosts' and the builder's series
through `query`. It asks the loopback port first, and the ClusterIP that `k8s/vars.yml` pins only
when the loopback port refuses or times out.

Typical usage example:

    for sample in query('homelab_host_reconcile_ok{host="daniel-pi0"}', reads):
        ...
"""

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Protocol

from lib.estate import shared_vars

PROMETHEUS_PORT = 9090
LOOPBACK = "127.0.0.1"
# Read the address from the inventory like `observability_loki_ip`, never through `prom_endpoint`,
# which decrypts.
CLUSTER_IP_KEY = "observability_prometheus_cluster_ip"
QUERY_TIMEOUT_S = 10
UNREACHABLE = "Prometheus unreachable on loopback and ClusterIP"


def fetch_url(url: str, timeout: float) -> bytes:
    """The body of an HTTP GET of `url`."""
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


class PrometheusReads(Protocol):
    """The two boundaries `query` crosses; `host_wait.HostReads` carries both."""

    @property
    def fetch(self) -> Callable[[str, float], bytes]: ...

    @property
    def cluster_ip(self) -> Callable[[], str | None]: ...


class PrometheusUnreachable(Exception):
    """Neither the loopback port nor the ClusterIP answered a query."""


def prometheus_cluster_ip() -> str | None:
    """Prometheus's ClusterIP as the inventory pins it, or None when absent."""
    return shared_vars().get(CLUSTER_IP_KEY) or None


def _refused_or_timed_out(exc: OSError) -> bool:
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, (ConnectionRefusedError, TimeoutError, socket.timeout))


def query(promql: str, reads: PrometheusReads) -> list[dict]:
    """The instant-vector result of `promql`: loopback first, then the ClusterIP.

    The ClusterIP is asked only when the loopback port refuses or times out.

    Raises:
        PrometheusUnreachable: Both refused or timed out, or the ClusterIP is not pinned.
        OSError: The answering Prometheus failed some other way.
        ValueError: The answer is not a Prometheus success.
    """
    params = urllib.parse.urlencode({"query": promql})
    cluster_ip = reads.cluster_ip()
    for address in (LOOPBACK, cluster_ip):
        if address is None:
            continue
        url = f"http://{address}:{PROMETHEUS_PORT}/api/v1/query?{params}"
        try:
            body = reads.fetch(url, QUERY_TIMEOUT_S)
        except OSError as exc:
            if _refused_or_timed_out(exc):
                continue
            raise
        answer = json.loads(body)
        if not isinstance(answer, dict) or answer.get("status") != "success":
            raise ValueError(f"Prometheus did not answer {promql!r} with success")
        return answer["data"]["result"]
    raise PrometheusUnreachable(UNREACHABLE)
