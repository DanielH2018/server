"""homelab-mcp — read-only MCP server exposing this server's live state.

Streamable-HTTP MCP server. Every tool is a read; there is no code path that
starts/stops/execs a container, writes a file, or reads a secret. The Traefik
router already gates requests on a bearer token, but we re-check it here too so
a peer on the shared docker network can't reach the tools by skipping Traefik.

The decisions that matter (container-field whitelist, file jail, token check)
live in safe_reads.py and are unit-tested offline; this file is the wiring.

Usage:

    python app.py

Takes no arguments. The image runs it as the container command, and it serves MCP over HTTP
until killed. `-h` and `--help` print this text and exit 0.

Environment:

    HOMELAB_MCP_TOKEN   bearer token every request must carry (required; the server exits without it)
    PORT                TCP port to listen on (default 8000)
    MCP_PUBLIC_HOST     external hostname Traefik forwards, allowlisted for the MCP transport
    HOMELAB_HA_TOKEN    Home Assistant token for the HA tools
    HA_URL, PROMETHEUS_URL, LOKI_URL, CLAUDE_LOKI_URL, KUBE_API_URL,
    DOCKER_PROXY_URL    base URLs of the services the read tools query
    HOMELAB_FILE_ROOT   directory the file-read tool is jailed to (default /srv/homelab-src)
    CERT_EXPIRY_DOMAINS, CERT_EXPIRY_PORTS   zone suffixes and ports the cert_expiry tool may dial
"""

from __future__ import annotations

import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

# Answer --help before the imports below, which need httpx and mcp installed.
if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)

import httpx
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, PlainTextResponse

import k8s_reads

# The image copies scripts/lib/obs_api.py flat beside this file.
import obs_api  # pyright: ignore[reportMissingImports]
import safe_reads
from refusing_server import RefusingServer
from safe_reads import ToolRefused

if TYPE_CHECKING:
    from starlette.applications import Starlette
    from starlette.middleware.base import RequestResponseEndpoint
    from starlette.requests import Request
    from starlette.responses import Response

TOKEN = os.environ.get("HOMELAB_MCP_TOKEN", "")
HA_TOKEN = os.environ.get("HOMELAB_HA_TOKEN", "")
PROMETHEUS = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")
LOKI = os.environ.get("LOKI_URL", "http://loki:3100")
# The observability Loki (verbatim prompt/response content). Only the metadata
# whitelist in k8s_reads.claude_event_rows and claude_code_usage's cost sums ever
# leave through this server.
CLAUDE_LOKI = os.environ.get("CLAUDE_LOKI_URL", "")
# In-cluster API access with the pod's own read-only ServiceAccount (rbac.yaml).
KUBE_API = os.environ.get("KUBE_API_URL", "https://kubernetes.default.svc")
_SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# Empty: the cluster is deliberately barred from the Docker socket, so the container tools
# are dark. Set the URL to re-light them on a host that can reach a docker-proxy.
DOCKER_PROXY = os.environ.get("DOCKER_PROXY_URL", "")
HA = os.environ.get("HA_URL", "http://home-assistant:8123")
FILE_ROOT = Path(os.environ.get("HOMELAB_FILE_ROOT", "/srv/homelab-src"))
FILE_MAX_BYTES = 256 * 1024
# The external hostname Traefik forwards. Must be allowlisted or the MCP transport's
# DNS-rebinding guard rejects the request with 421 before auth is ever checked.
PUBLIC_HOST = os.environ.get("MCP_PUBLIC_HOST", "")
# The zones cert_expiry may dial (comma-separated suffixes) and the ports it may use. Unset
# admits nothing: the tool then refuses every target rather than becoming a TCP-connect
# oracle sourced from the pod. builder.py:deployment sets both from `domain`.
CERT_EXPIRY_DOMAINS = os.environ.get("CERT_EXPIRY_DOMAINS", "")
CERT_EXPIRY_PORTS = os.environ.get("CERT_EXPIRY_PORTS", "443")

_client = httpx.Client(timeout=httpx.Timeout(15.0))
_hosts, _origins = safe_reads.allowed_hosts_and_origins(PUBLIC_HOST)
mcp = RefusingServer("homelab", refusals=(ToolRefused,))
_transport_security = (
    TransportSecuritySettings(allowed_hosts=_hosts, allowed_origins=_origins)
    if PUBLIC_HOST
    else None
)


def _get_json(
    url: str, params: dict | None = None, headers: dict | None = None
) -> dict:
    r = _client.get(url, params=params, headers=headers)
    r.raise_for_status()
    return r.json()


def _get_json_list(
    url: str, params: dict | None = None, headers: dict | None = None
) -> list[dict]:
    """The same read for an endpoint that answers a JSON array rather than an object."""
    r = _client.get(url, params=params, headers=headers)
    r.raise_for_status()
    return r.json()


def _docker_base() -> str:
    return safe_reads.docker_base_or_raise(DOCKER_PROXY)


_kube_client: httpx.Client | None = None


def _kube_get(path: str, params: dict | None = None) -> httpx.Response:
    """GET a Kubernetes API path as the pod's ServiceAccount.

    The client is built lazily (the SA dir only exists in-pod) and the token is
    re-read per request — kubelet rotates bound tokens, and a cached one goes
    stale after an hour.
    """
    global _kube_client
    client = _kube_client
    if client is None:
        client = _kube_client = httpx.Client(
            timeout=httpx.Timeout(15.0), verify=str(_SA_DIR / "ca.crt")
        )
    token = (_SA_DIR / "token").read_text().strip()
    r = client.get(
        f"{KUBE_API}{path}",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
    )
    r.raise_for_status()
    return r


def _prom_rows(promql: str) -> list[dict]:
    """A Prometheus instant query as {metric labels, value} rows.

    Every Prometheus and Loki read here goes through obs_api, the client probe.py shares
    (`scripts/lib/obs_api.py`, shipped into this image by defaults/main.yml).
    """
    return safe_reads.parse_metric(
        obs_api.get_json(obs_api.prom_query_url(PROMETHEUS, promql))
    )


def _loki_range(base: str, logql: str, limit: int, hours: float) -> list[dict]:
    """Loki range query over an explicit trailing window, newest first."""
    start, end = obs_api.trailing_window_ns(
        hours * 3600, datetime.now(timezone.utc).timestamp()
    )
    url = obs_api.loki_query_url(
        base, logql, limit, start=start, end=end, direction="backward"
    )
    return safe_reads.parse_loki(obs_api.get_json(url))


@mcp.tool()
def query_metric(promql: str) -> list[dict]:
    """Prometheus instant query. Returns {metric labels, value} rows."""
    return _prom_rows(promql)


@mcp.tool()
def query_logs(logql: str, limit: int = 100, hours: float = 24.0) -> list[dict]:
    """Loki range query over the trailing `hours` (default 24h, newest first).

    Returns {labels, ts, line} rows. Widen `hours` to reach older activity.
    """
    return _loki_range(LOKI, logql, limit, hours)


@mcp.tool()
def scrape_targets() -> list[dict]:
    """Prometheus scrape-target health (up/down + last error)."""
    return safe_reads.parse_targets(
        obs_api.get_json(obs_api.prom_targets_url(PROMETHEUS))
    )


@mcp.tool()
def list_pods(namespace: str = "") -> list[dict]:
    """All cluster pods (or one namespace): phase, ready, restarts, node.

    The cluster-API successor to list_containers (the Docker plane is retiring).
    """
    if namespace:
        if not k8s_reads.k8s_name_valid(namespace):
            raise ToolRefused("invalid namespace")
        path = f"/api/v1/namespaces/{namespace}/pods"
    else:
        path = "/api/v1/pods"
    return k8s_reads.parse_pod_list(_kube_get(path).json())


@mcp.tool()
def workload_status() -> list[dict]:
    """Every Deployment and DaemonSet with ready/desired counts and images."""
    return k8s_reads.parse_workloads(
        _kube_get("/apis/apps/v1/deployments").json(),
        _kube_get("/apis/apps/v1/daemonsets").json(),
    )


@mcp.tool()
def list_nodes() -> list[dict]:
    """Cluster nodes: Ready condition, schedulable, kubelet version."""
    return k8s_reads.parse_nodes(_kube_get("/api/v1/nodes").json())


@mcp.tool()
def pod_logs(name: str, namespace: str = "homelab", tail: int = 100) -> str:
    """Last `tail` lines of a pod's logs (bounded; cluster-API successor to container_logs)."""
    if not k8s_reads.k8s_name_valid(name):
        raise ToolRefused("invalid pod name")
    if not k8s_reads.k8s_name_valid(namespace):
        raise ToolRefused("invalid namespace")
    return safe_reads.redact_log_secrets(
        _kube_get(
            f"/api/v1/namespaces/{namespace}/pods/{name}/log",
            params={"tailLines": str(tail), "limitBytes": str(256 * 1024)},
        ).text
    )


@mcp.tool()
def list_containers() -> list[dict]:
    """All containers with state/status/image (no secrets)."""
    items = _get_json_list(f"{_docker_base()}/containers/json", {"all": "1"})
    return safe_reads.summarize_container_list(items)


@mcp.tool()
def container_status(name: str) -> dict:
    """Status/health/uptime for one container (no Env, no secrets)."""
    if not safe_reads.container_ref_valid(name):
        raise ToolRefused("invalid container name")
    return safe_reads.strip_container_fields(
        _get_json(f"{_docker_base()}/containers/{name}/json")
    )


@mcp.tool()
def service_health(name: str) -> dict:
    """Whether a container is running and, if it has a healthcheck, healthy."""
    if not safe_reads.container_ref_valid(name):
        raise ToolRefused("invalid container name")
    data = safe_reads.strip_container_fields(
        _get_json(f"{_docker_base()}/containers/{name}/json")
    )
    return {
        "name": data["name"],
        "running": data["running"],
        "health": data["health"],
        "status": data["status"],
    }


def _demux_docker_logs(raw: bytes) -> str:
    """Docker's log stream frames each chunk with an 8-byte header when the container has no TTY.

    Strip the headers; fall back to raw decode if the stream isn't framed (TTY containers).
    """
    out, i = [], 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        i += 8
        out.append(raw[i : i + size])
        i += size
    if not out:
        return raw.decode("utf-8", "replace")
    return b"".join(out).decode("utf-8", "replace")


@mcp.tool()
def container_logs(name: str, tail: int = 100) -> str:
    """Last `tail` lines of a container's logs (bounded)."""
    if not safe_reads.container_ref_valid(name):
        raise ToolRefused("invalid container name")
    r = _client.get(
        f"{_docker_base()}/containers/{name}/logs",
        params={"stdout": "1", "stderr": "1", "tail": str(tail)},
    )
    r.raise_for_status()
    return safe_reads.redact_log_secrets(_demux_docker_logs(r.content))


@mcp.tool()
def disk_health() -> list[dict]:
    """SMART summary per drive: status, wear, temperature, hours and error counts."""
    return safe_reads.drive_summaries(_prom_rows(safe_reads.DRIVE_QUERY))


@mcp.tool()
def cert_expiry(host: str, port: int = 443) -> dict:
    """TLS certificate expiry for host:port, for a hostname this homelab routes."""
    if not safe_reads.cert_target_allowed(
        host, port, CERT_EXPIRY_DOMAINS, CERT_EXPIRY_PORTS
    ):
        raise ToolRefused(
            f"{host}:{port} is not a TLS endpoint this homelab routes; cert_expiry accepts "
            f"a hostname under {CERT_EXPIRY_DOMAINS or '(no zone configured)'} "
            f"on port {CERT_EXPIRY_PORTS}"
        )
    ctx = safe_reads.tls_context()
    with socket.create_connection((host, port), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as ss:
            cert = ss.getpeercert()
    not_after = cert.get("notAfter") if cert else None
    if not isinstance(not_after, str):
        raise ToolRefused(f"no notAfter date in the certificate for {host}")
    expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(
        tzinfo=timezone.utc
    )
    return {
        "host": host,
        "not_after": not_after,
        "days_remaining": (expires - datetime.now(timezone.utc)).days,
    }


@mcp.tool()
def ha_state(entity_id: str) -> dict:
    """Live Home Assistant state for one entity."""
    if not safe_reads.entity_id_valid(entity_id):
        raise ToolRefused("invalid entity_id")
    data = _get_json(
        f"{HA}/api/states/{entity_id}", headers={"Authorization": f"Bearer {HA_TOKEN}"}
    )
    return {
        "entity_id": data.get("entity_id"),
        "state": data.get("state"),
        "attributes": data.get("attributes", {}),
        "last_updated": data.get("last_updated"),
    }


@mcp.tool()
def host_overview() -> dict:
    """Host CPU/memory/disk/load/temperature at a glance."""
    queries = {
        "load1": "node_load1",
        "cpu_used_pct": '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
        "mem_used_pct": "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
        "disk_root_used_pct": '100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})',
        "temp_celsius": "node_hwmon_temp_celsius",
    }
    return {k: _prom_rows(q) for k, q in queries.items()}


@mcp.tool()
def top_containers(by: str = "cpu", n: int = 5) -> list[dict]:
    """Top-N containers by cpu or memory (cAdvisor)."""
    if by == "mem":
        q = f'topk({n}, container_memory_working_set_bytes{{name!=""}})'
    else:
        q = f'topk({n}, rate(container_cpu_usage_seconds_total{{name!=""}}[5m]))'
    return _prom_rows(q)


# Each api_request event carries its own cost_usd. The cost counter carries session_id, so a
# sum of its live series drops every session whose series has gone stale.
_CLAUDE_COST_7D = (
    f"sum_over_time({obs_api.CLAUDE_CODE_STREAM} | event_name=`api_request` "
    "| unwrap cost_usd [7d])"
)


def _claude_loki_rows(logql: str) -> list[dict]:
    """A LogQL metric query against the observability Loki, at now, as {labels, value} rows.

    Loki serves Prometheus's instant-query path and response shape under `/loki`.
    """
    base = k8s_reads.claude_loki_base_or_raise(CLAUDE_LOKI)
    return safe_reads.parse_metric(
        obs_api.get_json(obs_api.prom_query_url(f"{base}/loki", logql))
    )


@mcp.tool()
def claude_code_usage() -> dict:
    """Claude Code telemetry at a glance, from the otel-collector's Prometheus metrics.

    Totals plus by-model / by-type breakdowns. Empty until a Claude Code session has
    exported to the collector. The two cost fields sum the trailing 7 days of api_request
    events in the observability Loki. Cost is an API-equivalent estimate, not real spend on
    a subscription plan.
    """
    queries = {
        "sessions": 'sum({__name__=~"claude_code_session_count.*"})',
        "active_time_seconds": 'sum({__name__=~"claude_code_active_time.*"})',
        "lines_of_code": 'sum({__name__=~"claude_code_lines_of_code.*"})',
        "commits": 'sum({__name__=~"claude_code_commit_count.*"})',
        "pull_requests": 'sum({__name__=~"claude_code_pull_request_count.*"})',
        "tokens_by_type": 'sum by (type) ({__name__=~"claude_code_token_usage.*"})',
        "tokens_by_model": 'sum by (model) ({__name__=~"claude_code_token_usage.*"})',
    }
    usage = {k: _prom_rows(q) for k, q in queries.items()}
    usage["cost_usd_estimated_7d"] = _claude_loki_rows(f"sum({_CLAUDE_COST_7D})")
    usage["cost_by_model_usd_7d"] = _claude_loki_rows(
        f"sum by (model) ({_CLAUDE_COST_7D})"
    )
    return usage


@mcp.tool()
def claude_code_events(limit: int = 100, hours: float = 24.0) -> list[dict]:
    """Recent Claude Code events: tool decisions, API calls, MCP connections, mode changes.

    The full set is tool decisions, api_request / api_error / api_refusal,
    mcp_server_connection, and permission-mode changes.

    Metadata ONLY — the source (the observability Loki) stores prompts, responses and tool output
    verbatim, and that content must never gain a LAN-reachable path (KL1), so rows are projected
    through k8s_reads.CLAUDE_EVENT_FIELDS and the log body is dropped entirely. query_logs cannot
    reach this store; it reads the homelab Loki.
    """
    base = k8s_reads.claude_loki_base_or_raise(CLAUDE_LOKI)
    parsed = _loki_range(base, obs_api.CLAUDE_CODE_STREAM, limit, hours)
    return k8s_reads.claude_event_rows(parsed)


@mcp.tool()
def read_file(path: str) -> str:
    """Read a text file under the mounted k8s/, estate/ and tests/ trees (read-only, jailed).

    Rejects paths that escape the tree or name a secret/key file.
    """
    if safe_reads.path_is_denied(path):
        raise ToolRefused("access to that path is denied")
    resolved = safe_reads.resolve_within_jail(FILE_ROOT, path)
    if not resolved.is_file():
        raise ToolRefused("not a file")
    if resolved.stat().st_size > FILE_MAX_BYTES:
        raise ToolRefused(f"file exceeds {FILE_MAX_BYTES // 1024}KB read cap")
    return resolved.read_text(encoding="utf-8", errors="replace")


@mcp.tool()
def list_files(directory: str = ".") -> list[dict]:
    """List entries under the mounted k8s/, estate/ and tests/ trees (jailed; secrets hidden)."""
    resolved = safe_reads.resolve_within_jail(FILE_ROOT, directory)
    if not resolved.is_dir():
        raise ToolRefused("not a directory")
    rel_base = directory.rstrip("/")
    entries = []
    for child in sorted(resolved.iterdir()):
        rel = f"{rel_base}/{child.name}" if rel_base not in ("", ".") else child.name
        if safe_reads.path_is_denied(rel):
            continue
        try:
            safe_reads.resolve_within_jail(FILE_ROOT, rel)
        except ToolRefused:
            continue  # symlink to a denied file or outside the jail
        entries.append({"name": child.name, "is_dir": child.is_dir()})
    return entries


class _BearerAuth(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if request.url.path == "/health":
            return await call_next(request)
        if not safe_reads.bearer_token_valid(
            request.headers.get("authorization"), TOKEN
        ):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def build_app() -> Starlette:
    app = mcp.streamable_http_app(transport_security=_transport_security)
    app.add_middleware(_BearerAuth)
    app.add_route("/health", lambda request: PlainTextResponse("ok"), methods=["GET"])
    return app


if __name__ == "__main__":
    import uvicorn

    if not TOKEN:
        raise SystemExit("HOMELAB_MCP_TOKEN is required")
    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
