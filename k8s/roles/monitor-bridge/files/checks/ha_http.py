"""Home Assistant's WebSocket API, for monitor-bridge: stored HTTP settings and Repairs notices.

Two rows share one client and HA_TOKEN. `ha_trusted_proxies` reads the live HTTP settings and
`ha_repairs` reads the Repairs list. They are two rows because only the Repairs rule opts out of
the 48-hour escalation, and an open notice must not hold the settings row down.

HA keeps its `http:` settings in its own store, not in `configuration.yaml`, so git cannot pin
them (k8s/roles/home-assistant/docs/platform.md, *HTTP settings live in HA's storage*). The store
must trust the pod CIDR and every `cloudflare_ips` range, honour X-Forwarded-For, and ban. A
missing Cloudflare range makes HA resolve the Cloudflare edge as the client on the public
route, so one ban locks out everyone behind that edge. This check reads the store's `stable`
slot over the admin-only `http/config` WebSocket command and alerts on any difference. It never
writes the store.

`ha_repairs` sends `repairs/list_issues` and is down while a notice that nobody ignored is
listed, or while the list cannot be read.

`HA_TRUSTED_PROXIES_EXPECTED` renders from the same `cloudflare_ips` list as
`CLOUDFLARE_IPS_EXPECTED`, so a Cloudflare change that turns `cloudflare_ips_drift` red turns
this row red too once the list is updated, until the store follows.

The WebSocket client is a minimal copy of `scripts/diagnostics/probe_lib/ha.py`'s, over plain
`ws://` to the in-cluster Service. It is a copy rather than an import because every edit to a
module the pod shares with `scripts/` restarts the bridge.
`read` is each check's seam, so a test hands in a canned answer rather than patching this module.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass
import ipaddress
import json
import os
import socket
import struct
from typing import Protocol
from urllib.parse import urlsplit

from bridge.common import HTTP_TIMEOUT
from bridge.config import Config
from bridge.sources import Sources
from bridge.types import CheckResult, JsonObject


@dataclass(frozen=True)
class HttpSettings:
    """The `stable` slot's fields this check reads, parsed where they are read."""

    trusted_proxies: frozenset[str]
    use_x_forwarded_for: bool
    ip_ban_enabled: bool


def normalise_networks(values: list[str]) -> frozenset[str]:
    """Each CIDR in the form HA stores it (`str(ip_network(v))`), so spelling never reads as drift.

    Raises ValueError naming the first value that is not a network.
    """
    return frozenset(str(ipaddress.ip_network(v.strip(), strict=False)) for v in values)


def parse_http_settings(result: JsonObject) -> HttpSettings:
    """`http/config`'s result as HttpSettings. Raises RuntimeError on a shape HA does not send.

    HA's schema defaults `ip_ban_enabled` to on and leaves `use_x_forwarded_for` and
    `trusted_proxies` absent until set.
    """
    stable = result.get("stable")
    if not isinstance(stable, dict):
        raise RuntimeError("http/config result has no stable slot")
    proxies = stable.get("trusted_proxies", [])
    xff = stable.get("use_x_forwarded_for", False)
    ban = stable.get("ip_ban_enabled", True)
    if not (
        isinstance(proxies, list)
        and all(isinstance(p, str) for p in proxies)
        and isinstance(xff, bool)
        and isinstance(ban, bool)
    ):
        raise RuntimeError("http/config stable slot has an unexpected shape")
    try:
        networks = normalise_networks([p for p in proxies if isinstance(p, str)])
    except ValueError as e:
        raise RuntimeError(
            "http/config trusted_proxies holds a non-network: %s" % e
        ) from e
    return HttpSettings(networks, xff, ban)


def http_settings_verdict(live: HttpSettings, expected: frozenset[str]) -> CheckResult:
    """(ok, msg, details) for the live store against the expected proxies. Pure."""
    missing = sorted(expected - live.trusted_proxies)
    extra = sorted(live.trusted_proxies - expected)
    details = ["missing %s" % c for c in missing] + ["extra %s" % c for c in extra]
    if not live.use_x_forwarded_for:
        details.append("use_x_forwarded_for off")
    if not live.ip_ban_enabled:
        details.append("ip_ban_enabled off")
    if not details:
        return CheckResult(
            True,
            "HA http settings match (%d trusted proxies, X-Forwarded-For and ip_ban on)"
            % len(expected),
        )
    return CheckResult(
        False,
        "HA's stored http settings DRIFTED — %s — set them on HA's Network page or through "
        "http/config/configure (k8s/roles/home-assistant/docs/platform.md)"
        % ", ".join(details),
        details,
    )


def _ws_frame(payload: str) -> bytes:
    """One masked client text frame (FIN=1, opcode 0x1), as RFC 6455 requires of a client."""
    data = payload.encode()
    n = len(data)
    header = bytearray([0x81])
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", n)
    mask = os.urandom(4)
    return bytes(header) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


class NotAdminToken(RuntimeError):
    """HA refused a command because HA_TOKEN belongs to a user who is not an admin."""


class Messages(Protocol):
    """A WebSocket connection carrying one JSON message per frame."""

    def send(self, msg: JsonObject) -> None: ...

    def recv(self) -> JsonObject: ...


class _Conn:
    """A WebSocket connection that sends and receives one JSON message per frame."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buf = bytearray()

    def _exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise RuntimeError("HA closed the websocket")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def handshake(self, host: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        self._sock.sendall(
            (
                "GET /api/websocket HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\n"
                "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n" % (host, key)
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            head += self._exact(1)
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if status.split()[1:2] != ["101"]:
            raise RuntimeError("websocket upgrade refused: %s" % status)

    def send(self, msg: JsonObject) -> None:
        self._sock.sendall(_ws_frame(json.dumps(msg)))

    def recv(self) -> JsonObject:
        opcode = self._exact(1)[0] & 0x0F
        length = self._exact(1)[0] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._exact(8))[0]
        payload = self._exact(length)
        if opcode == 0x8:
            raise RuntimeError("HA closed the websocket")
        msg = json.loads(payload.decode())
        if not isinstance(msg, dict):
            raise RuntimeError("websocket message is not an object")
        return msg


def exchange(conn: Messages, token: str, command: str) -> JsonObject:
    """Authenticate on an upgraded connection, send `command`, and return its result."""
    conn.recv()  # auth_required
    conn.send({"type": "auth", "access_token": token})
    if conn.recv().get("type") != "auth_ok":
        raise RuntimeError("HA rejected the token")
    conn.send({"id": 1, "type": command})
    reply = conn.recv()
    if reply.get("success") is not True:
        error = reply.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if code == "unauthorized":
            raise NotAdminToken(
                "%s needs an admin's token; mint monitor_bridge_ha_token as an admin"
                % command
            )
        raise RuntimeError("%s failed: %s" % (command, code))
    result = reply.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("%s returned no result object" % command)
    return result


def read_result(url: str, token: str, command: str) -> JsonObject:
    """One command's result, read over `ws://` from HA's in-cluster URL."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or 8123
    try:
        with socket.create_connection((host, port), timeout=HTTP_TIMEOUT) as sock:
            conn = _Conn(sock)
            conn.handshake("%s:%d" % (host, port))
            return exchange(conn, token, command)
    except (OSError, ValueError) as e:
        raise RuntimeError("HA websocket at %s:%d: %s" % (host, port, e)) from e


def read_http_settings(url: str, token: str) -> HttpSettings:
    """The live store's settings."""
    return parse_http_settings(read_result(url, token, "http/config"))


def parse_open_repairs(result: JsonObject) -> list[str]:
    """`repairs/list_issues`'s result as `<integration>: <issue_id>` per notice nobody ignored.

    HA lists active notices only, and sets `ignored` on one the user ignored or dismissed.
    `issue_domain` names the integration concerned when another one raised the notice. Raises
    RuntimeError on a shape HA does not send, so a bad read never reads as no notices.
    """
    issues = result.get("issues")
    if not isinstance(issues, list):
        raise RuntimeError("repairs/list_issues result has no issues list")
    names = []
    for issue in issues:
        if not isinstance(issue, dict):
            raise RuntimeError("repairs/list_issues holds a non-object")
        domain = issue.get("domain")
        concerns = issue.get("issue_domain")
        issue_id = issue.get("issue_id")
        ignored = issue.get("ignored")
        if not (
            isinstance(domain, str)
            and isinstance(issue_id, str)
            and isinstance(ignored, bool)
            and (concerns is None or isinstance(concerns, str))
        ):
            raise RuntimeError("repairs/list_issues notice has an unexpected shape")
        if not ignored:
            names.append("%s: %s" % (concerns or domain, issue_id))
    return sorted(names)


def read_open_repairs(url: str, token: str) -> list[str]:
    """The notices HA's Repairs page lists and nobody ignored."""
    return parse_open_repairs(read_result(url, token, "repairs/list_issues"))


def ha_trusted_proxies(
    cfg: Config,
    read: Callable[[str, str], HttpSettings] = read_http_settings,
) -> CheckResult:
    """The row's verdict. Empty HA_URL, HA_TOKEN or expected list disables it (stays up)."""
    if not cfg.HA_URL or not cfg.HA_TOKEN or not cfg.HA_TRUSTED_PROXIES_EXPECTED:
        return CheckResult(
            True, "HA http settings check disabled (no URL, token or list)"
        )
    try:
        live = read(cfg.HA_URL, cfg.HA_TOKEN)
    except NotAdminToken as e:
        return CheckResult(
            False, "HA's http settings unverified: %s" % e, ["token not admin"]
        )
    except RuntimeError as e:
        return CheckResult(
            False,
            "failed to read HA's http settings — unverified: %s" % e,
            ["read failed"],
        )
    return http_settings_verdict(
        live, normalise_networks(sorted(cfg.HA_TRUSTED_PROXIES_EXPECTED))
    )


def check_ha_trusted_proxies(cfg: Config, _src: Sources) -> CheckResult:
    return ha_trusted_proxies(cfg)


def ha_repairs(
    cfg: Config,
    read: Callable[[str, str], list[str]] = read_open_repairs,
) -> CheckResult:
    """The row's verdict. Empty HA_URL or HA_TOKEN disables it (stays up).

    A failed read carries no details, so the rule's summary falls back to its could-not-read text.
    """
    if not cfg.HA_URL or not cfg.HA_TOKEN:
        return CheckResult(True, "HA Repairs check disabled (no URL or token)")
    try:
        notices = read(cfg.HA_URL, cfg.HA_TOKEN)
    except RuntimeError as e:
        return CheckResult(
            False, "failed to read HA's Repairs list — unverified: %s" % e
        )
    if not notices:
        return CheckResult(True, "HA lists no open Repairs notice")
    return CheckResult(
        False,
        "open HA Repairs notices — %s — fix or ignore each under Settings, Repairs"
        % ", ".join(notices),
        notices,
    )


def check_ha_repairs(cfg: Config, _src: Sources) -> CheckResult:
    return ha_repairs(cfg)
