"""Pure, offline-testable logic for the homelab-mcp server.

Everything that decides what leaves the box lives here — the container-field
whitelist, the file-read jail, the path denylist, and the bearer-token check —
so it can be unit-tested without a running MCP server or any network. app.py is
the thin MCPServer wiring on top; the risky decisions are all in this module.
"""

from __future__ import annotations

import hmac
import re
import ssl
from pathlib import Path, PurePosixPath
from urllib.parse import unquote


class ToolRefused(ValueError):
    """A call a tool declines; the client reads the message, so it holds no internals."""


# docker-proxy runs CONTAINERS=1, so GET /containers/{id}/json returns the
# container's full Config incl. Env (its secrets) and haproxy can't body-filter.
# The MCP must never pass those through: build the reply from an explicit
# allowlist of non-secret fields instead of redacting a copy of the raw inspect.
_STATE_FIELDS = ("Status", "Running", "StartedAt", "FinishedAt", "ExitCode")


def strip_container_fields(inspect: dict) -> dict:
    """Reduce a docker inspect object to non-secret status fields only.

    Reads named keys out of the raw inspect; never spreads it. In particular
    Config.Env, Mounts, and the raw Config are dropped entirely.
    """
    state = inspect.get("State") or {}
    health = state.get("Health") or {}
    config = inspect.get("Config") or {}
    out = {
        "name": (inspect.get("Name") or "").lstrip("/"),
        "image": config.get("Image"),
        "restart_count": inspect.get("RestartCount"),
        "created": inspect.get("Created"),
        "health": health.get("Status"),
    }
    for key in _STATE_FIELDS:
        out[key.lower() if key != "ExitCode" else "exit_code"] = state.get(key)
    return out


def summarize_container_list(items: list[dict]) -> list[dict]:
    """Summarize GET /containers/json rows.

    This endpoint omits Env, but we still project an explicit allowlist rather than trusting that.
    """
    rows = []
    for it in items:
        names = it.get("Names") or []
        rows.append(
            {
                "name": (names[0] if names else "").lstrip("/"),
                "image": it.get("Image"),
                "state": it.get("State"),
                "status": it.get("Status"),
            }
        )
    return rows


# DECIDED: a copy of monitor-bridge's envelope rule (`bridge/net.py:_query_result`), not an
# import: the image carries only this role's files and obs_api, and obs_api stays a transport.
def _envelope_list(resp: object, key: str) -> list[dict]:
    """The list of objects at `resp["data"][key]` in a Prometheus or Loki answer.

    An absent `data` or `key` reads as an empty list.

    Raises:
        ValueError: `resp` or its `data` is not an object, `data[key]` is not a list, or an
            entry is not an object. A `"data": null` raises rather than reading as empty.
    """
    if not isinstance(resp, dict):
        raise ValueError(f"the answer is {type(resp).__name__}, not a JSON object")
    data = resp.get("data", {})
    if not isinstance(data, dict):
        raise ValueError(f"the answer's data is {type(data).__name__}, not an object")
    entries = data.get(key, [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError(f"the answer's data.{key} is not a list of objects")
    return entries


def parse_metric(resp: dict) -> list[dict]:
    """Flatten a Prometheus instant-query response to {labels, value} rows.

    Raises:
        ValueError: the envelope is malformed, or a series' `metric` is not an object or its
            `value` is not a `[timestamp, value]` pair.
    """
    result = _envelope_list(resp, "result")
    rows = []
    for series in result:
        metric = series.get("metric") or {}
        if not isinstance(metric, dict):
            raise ValueError("a series' metric is not an object")
        value = series.get("value") or [None, None]
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError("a series' value is not a [timestamp, value] pair")
        rows.append({"metric": metric, "value": value[-1]})
    return rows


# Each `drive_summaries` field, by the smartctl-exporter series that holds it.
_DRIVE_FIELDS = {
    "smartctl_device_smart_status": "smart_passed",
    "smartctl_device_critical_warning": "critical_warning",
    "smartctl_device_media_errors": "media_errors",
    "smartctl_device_available_spare": "available_spare_pct",
    "smartctl_device_percentage_used": "percentage_used",
    "smartctl_device_temperature": "temp_celsius",
    "smartctl_device_power_on_seconds": "power_on_hours",
}
# `smartctl_device` carries the model. The temperature series also hold the drive's limits.
DRIVE_QUERY = (
    f'{{__name__=~"smartctl_device|{"|".join(_DRIVE_FIELDS)}",job="smartctl",'
    'temperature_type=~"|current"}'
)


def drive_summaries(rows: list[dict]) -> list[dict]:
    """`DRIVE_QUERY`'s rows as one summary per drive, ordered by host and device."""
    drives: dict[tuple[str, str], dict] = {}
    for row in rows:
        labels = row["metric"]
        host, device = labels["instance"], labels["device"]
        drive = drives.setdefault((host, device), {"host": host, "device": device})
        name = labels["__name__"]
        if name == "smartctl_device":
            drive["model"] = labels["model_name"]
            continue
        value = float(row["value"])
        if name == "smartctl_device_smart_status":
            drive[_DRIVE_FIELDS[name]] = value == 1
        elif name == "smartctl_device_power_on_seconds":
            drive[_DRIVE_FIELDS[name]] = value / 3600
        else:
            drive[_DRIVE_FIELDS[name]] = value
    return [drives[key] for key in sorted(drives)]


def parse_targets(resp: dict) -> list[dict]:
    """Reduce Prometheus /api/v1/targets to health per target."""
    active = _envelope_list(resp, "activeTargets")
    rows = []
    for t in active:
        labels = t.get("labels") or {}
        rows.append(
            {
                "job": labels.get("job"),
                "instance": labels.get("instance"),
                "health": t.get("health"),
                "last_error": t.get("lastError") or "",
            }
        )
    return rows


# Credentials the apps write into their own log lines. Alloy redacts new records on the way into
# Loki, but the older records stay for its 744h retention and a pod's live log never passes
# through Alloy. The image imports no first-party module, so everything down to
# `redact_log_secrets` copies `scripts/diagnostics/probe_lib/core.py` rather than import it, and
# `tests/test_safe_reads.py` requires both to print the same lines.
_LOG_SECRET_RE = re.compile(r"(refresh_token[\"']?:\s*[\"']?)[0-9a-f]{32,}")

# No separator is required: a raw JSON body may spell `&` as `\u0026`.
_APIKEY_RE = re.compile(r"(apikey=)[^&#;\s\"'\\]+", re.IGNORECASE)

# Each class stops at a JSON string's end.
_LOG_TOKEN_RES = (
    re.compile(r"(discord(?:app)?\.com/api/webhooks/[0-9]+/)[A-Za-z0-9_-]{20,}"),
    re.compile(r"(/api/webhook/)[0-9A-Za-z_-]{16,}"),
    re.compile(r"(AUTH_SECRET(?: already exists)?: )[A-Za-z0-9+/=]+"),
)

_REDACTED = "<redacted>"

_SECRET_NAME_PARTS = (
    "apikey",
    "password",
    "passkey",
    "webhook",
    "token",
    "secret",
    "credential",
    "cookie",
    "auth",
)

# Matched whole, not as substrings, so `sortKey=date` still prints.
_SECRET_NAMES = frozenset({"key", "rsskey", "pass", "torrentpass", "code"})

# A URL query parameter inside any text, the JSON-escaped `\u0026` included.
_QUERY_PARAM_RE = re.compile(r"([?&;]|u0026)([^=&#?;\s\"'\\]+)=([^&#;?\s\"'\\]*)")

# `%3F`/`%26`/`%3B` separate and `%3D` assigns, in either hex case.
_ENCODED_QUERY_PARAM_RE = re.compile(
    r"(%3F|%26|%3B)([^=&#?;%\s\"'\\]+)(%3D)((?:(?!%26|%3B|%23)[^&#;\s\"'\\])*)",
    re.IGNORECASE,
)

# Subsonic names redact under `/rest/` only: a bare `p=` is pagination on other paths.
_SUBSONIC_PARAM_RES = tuple(
    re.compile(rf"((?<![A-Za-z_.~%-])/rest/[^\"\s]*(?:[?&]|u0026){name}=)[^&\"\s\\]+")
    for name in ("u", "t", "s", "p")
)

# A private tracker's announce URL carries its passkey in the path.
_ANNOUNCE_KEY_RES = (
    re.compile(r"(/|%2F)[0-9A-Z_-]{16,}(?=(?:/|%2F)announce)", re.IGNORECASE),
    re.compile(r"((?:/|%2F)announce(?:\.php)?(?:/|%2F))[0-9A-Z_-]{16,}", re.IGNORECASE),
)


def _name_is_secret(name: str) -> bool:
    low = unquote(name).lower().replace("_", "").replace("-", "")
    return low in _SECRET_NAMES or any(part in low for part in _SECRET_NAME_PARTS)


def _redact_url_secrets(text: str) -> str:
    def _sub(m: re.Match[str]) -> str:
        if m.group(3) and _name_is_secret(m.group(2)):
            return f"{m.group(1)}{m.group(2)}={_REDACTED}"
        return m.group(0)

    def _encoded_sub(m: re.Match[str]) -> str:
        if m.group(4) and _name_is_secret(m.group(2)):
            return f"{m.group(1)}{m.group(2)}{m.group(3)}{_REDACTED}"
        return m.group(0)

    for pattern in (*_SUBSONIC_PARAM_RES, *_ANNOUNCE_KEY_RES):
        text = pattern.sub(rf"\g<1>{_REDACTED}", text)
    text = _QUERY_PARAM_RE.sub(_sub, text)
    return _ENCODED_QUERY_PARAM_RE.sub(_encoded_sub, text)


def redact_log_secrets(text: str) -> str:
    """Return `text` with the logged credential values replaced by `<redacted>`."""
    for pattern in (_LOG_SECRET_RE, _APIKEY_RE, *_LOG_TOKEN_RES):
        text = pattern.sub(rf"\g<1>{_REDACTED}", text)
    return _redact_url_secrets(text)


def parse_loki(resp: dict) -> list[dict]:
    """Flatten a Loki query_range response to {stream, ts, line} rows, credentials redacted.

    Raises:
        ValueError: the envelope is malformed, or a stream's labels are not an object, its
            `values` are not a list, or an entry is not a `[ts, line]` pair with a string line.
    """
    result = _envelope_list(resp, "result")
    rows = []
    for stream in result:
        labels = stream.get("stream") or {}
        if not isinstance(labels, dict):
            raise ValueError("a stream's labels are not an object")
        values = stream.get("values") or []
        if not isinstance(values, list):
            raise ValueError("a stream's values are not a list")
        for entry in values:
            if (
                not isinstance(entry, list)
                or len(entry) != 2
                or not isinstance(entry[1], str)
            ):
                raise ValueError(
                    "a stream value is not a [ts, line] pair with a string line"
                )
            ts, line = entry
            rows.append({"labels": labels, "ts": ts, "line": redact_log_secrets(line)})
    return rows


# Downstream URL-path guards
# `name` (docker) and `entity_id` (Home Assistant) get interpolated into an
# outbound URL path, and httpx does not percent-encode an f-string path segment.
# A value carrying `/`, `?`, `..`, or `%` would steer the request to a different
# endpoint (e.g. the container-logs tool onto the inspect route, which leaks Env).
# Constrain each to the character set its downstream actually uses before it
# reaches the URL.
def container_ref_valid(name: str) -> bool:
    """True if `name` is a bare docker container name/id (no URL-path characters)."""
    return (
        bool(name)
        and name[0].isascii()
        and name[0].isalnum()
        and all(c.isascii() and (c.isalnum() or c in "_.-") for c in name)
    )


def _is_ha_slug(part: str) -> bool:
    """True for a Home Assistant identifier segment — ascii [a-z0-9_], non-empty."""
    return bool(part) and all(
        c.isascii() and (c.islower() or c.isdigit() or c == "_") for c in part
    )


def entity_id_valid(entity_id: str) -> bool:
    """True if `entity_id` is a bare Home Assistant `domain.object_id` slug."""
    domain, dot, obj = entity_id.partition(".")
    return dot == "." and "." not in obj and _is_ha_slug(domain) and _is_ha_slug(obj)


# File-read jail
# The container bind-mounts the checkout's k8s/, estate/ and tests/ read-only;
# these guards keep a read_file tool inside them. secrets/ and the age private key
# (~/.config/sops) live outside the mounts, so the worst a jail bug could leak is
# repo content, and secret file names are additionally denied below.
_DENIED_BASENAMES = {"secrets.yml", "secrets.yaml", "keys.txt"}
_DENIED_PARTS = {"secrets"}
_DENIED_SUFFIXES = (".age", ".agekey", ".key", ".pem", ".p12", ".pfx")


def path_is_denied(rel: str) -> bool:
    """True if any path component names a secret file/dir or key material."""
    for part in PurePosixPath(rel).parts:
        low = part.lower()
        if low in _DENIED_BASENAMES or low in _DENIED_PARTS:
            return True
        if low.endswith(_DENIED_SUFFIXES):
            return True
    return False


def resolve_within_jail(root: Path, rel: str) -> Path:
    """Resolve `rel` under `root`, rejecting escapes.

    Path.resolve() collapses `..` and follows symlinks, so a link pointing out
    of the jail is caught by the containment check too.
    """
    if "\x00" in rel:
        raise ToolRefused("path contains null byte")
    if PurePosixPath(rel).is_absolute():
        raise ToolRefused("absolute paths are not allowed")
    root_resolved = root.resolve()
    candidate = (root_resolved / rel).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ToolRefused("path escapes the jail")
    # Re-check the denylist on the RESOLVED path. read_file runs path_is_denied on
    # the pre-resolution name only, so a benignly-named symlink pointing at a denied
    # file inside the jail (e.g. -> vars/secrets.yml) would otherwise slip through.
    if candidate != root_resolved and path_is_denied(
        str(candidate.relative_to(root_resolved))
    ):
        raise ToolRefused("path resolves to a denied file")
    return candidate


def bearer_token_valid(header: str | None, expected: str) -> bool:
    """Constant-time check of an `Authorization: Bearer <token>` header."""
    prefix = "Bearer "
    if not expected or not header or not header.startswith(prefix):
        return False
    # DECIDED: the app validates its own bearer; the Traefik Header() rule is defence in depth,
    # not the only gate.
    return hmac.compare_digest(
        header[len(prefix) :].encode("utf-8", "surrogatepass"),
        expected.encode("utf-8", "surrogatepass"),
    )


def cert_target_allowed(host: str, port: int, domains: str, ports: str = "443") -> bool:
    """True if `host:port` is a TLS endpoint this homelab routes, by the operator's own list.

    `cert_expiry` is the one tool that hands caller input straight to `socket.create_connection`.
    Its siblings each constrain their input to the character set the downstream uses
    (container_ref_valid, entity_id_valid, k8s_name_valid); this is the same idea for a socket:
    the destination is bounded to the hostnames Traefik serves, so a bearer holder cannot use
    the pod as a TCP-connect oracle against the pod network, the LAN or the internet.

    `domains` is a comma-separated list of zone suffixes (`CERT_EXPIRY_DOMAINS`, rendered from
    `domain`); a host matches when it IS a listed zone or sits under one. The match is on a
    label boundary — `evil-example.com` does not match `example.com` — and an IP literal never
    matches, because a zone suffix is a name. `ports` is the same shape for the port
    (`CERT_EXPIRY_PORTS`, default 443: everything this homelab serves TLS on sits behind
    Traefik's one HTTPS entrypoint). An empty `domains` admits nothing rather than everything.
    """
    zones = [z.strip().lower().rstrip(".") for z in domains.split(",") if z.strip()]
    allowed_ports = {int(p) for p in ports.split(",") if p.strip().isdigit()}
    name = host.strip().lower().rstrip(".")
    if not name or not zones or port not in allowed_ports:
        return False
    if not all(c.isascii() and (c.isalnum() or c in ".-") for c in name):
        return False
    return any(name == z or name.endswith("." + z) for z in zones)


def allowed_hosts_and_origins(public_host: str) -> tuple[list[str], list[str]]:
    """Trusted Host/Origin allowlist for the MCP transport's DNS-rebinding guard.

    `public_host` is the external hostname Traefik forwards (e.g. mcp.local.<domain>).
    Without it the transport's default guard rejects any non-localhost Host header with
    a 421 before auth is ever reached.
    """
    if not public_host:
        return [], []
    hosts = [public_host, "127.0.0.1:8000", "localhost:8000"]
    origins = [f"https://{public_host}"]
    return hosts, origins


def docker_base_or_raise(url: str) -> str:
    """The docker-proxy base URL, or a clear error while the container tools are dark.

    Empty since the k8s rehome: the cluster is deliberately barred from the Docker
    socket (Security M1), so an unreachable-host traceback would misread as an outage.
    The Phase G cluster-API successor replaces these tools; until then the error says so.
    """
    if not url:
        raise ToolRefused(
            "container tools are dark: the cluster is barred from the Docker socket "
            "(Security M1). Use the cluster-API successors instead — list_pods, "
            "workload_status, list_nodes, pod_logs. The Docker-plane originals "
            "retire with the Phase F drain."
        )
    return url


def tls_context() -> ssl.SSLContext:
    """A client TLS context with the protocol floor stated rather than inherited.

    `ssl.create_default_context()` already refuses TLS below 1.2 on this Python, so the
    assignment changes no handshake.
    """
    # DECIDED: state the floor instead of leaving it to the platform default. CodeQL's
    # py/insecure-protocol reads a bare default context as permitting TLSv1 and TLSv1_1, and
    # a hand-dismissal of that alert does not survive the next file move. (ADR-0016)
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx
