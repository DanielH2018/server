"""Home Assistant's stored HTTP settings and Repairs list, over its admin WebSocket.

`read_http_settings` and `read_open_repairs` are exercised against a local WebSocket server that
answers the way HA 2026.12's `http/config` and `repairs/list_issues` handlers do, so the framing
and the parse meet a real socket. Each check's `read` is its seam, so nothing here patches the
module.
"""

from dataclasses import replace
import json
import socket
import struct
import threading

import pytest

import checks.ha_http as ha_http
from checks.ha_http import HttpSettings

POD = "10.42.0.0/16"
CF = ["173.245.48.0/20", "104.16.0.0/13", "2400:cb00::/32"]
EXPECTED = frozenset([POD, *CF])
GOOD = HttpSettings(EXPECTED, use_x_forwarded_for=True, ip_ban_enabled=True)


def test_an_extra_proxy_is_flagged():
    live = replace(GOOD, trusted_proxies=EXPECTED | {"192.168.1.0/24"})
    result = ha_http.http_settings_verdict(live, EXPECTED)
    assert not result.ok
    assert result.details == ("extra 192.168.1.0/24",)


@pytest.mark.parametrize(
    ("field", "detail"),
    [
        ("use_x_forwarded_for", "use_x_forwarded_for off"),
        ("ip_ban_enabled", "ip_ban_enabled off"),
    ],
)
def test_a_flag_turned_off_is_flagged(field: str, detail: str):
    result = ha_http.http_settings_verdict(replace(GOOD, **{field: False}), EXPECTED)
    assert not result.ok
    assert result.details == (detail,)


def test_the_parse_normalises_spelling_and_applies_ha_defaults():
    parsed = ha_http.parse_http_settings(
        {"stable": {"trusted_proxies": ["2400:CB00:0::/32"], "server_port": 8123}}
    )
    assert parsed == HttpSettings(frozenset(["2400:cb00::/32"]), False, True)


def _server_frame(msg: dict) -> bytes:
    data = json.dumps(msg).encode()
    if len(data) < 126:
        return bytes([0x81, len(data)]) + data
    return bytes([0x81, 126]) + struct.pack(">H", len(data)) + data


def _read_client_frame(conn: socket.socket) -> dict:
    head = conn.recv(2)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", conn.recv(2))[0]
    mask = conn.recv(4)
    data = b""
    while len(data) < length:
        data += conn.recv(length - len(data))
    return json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _serve_once(listener: socket.socket, result: dict, received: list) -> None:
    conn, _ = listener.accept()
    with conn:
        request = b""
        while b"\r\n\r\n" not in request:
            request += conn.recv(1024)
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
        conn.sendall(_server_frame({"type": "auth_required"}))
        received.append(_read_client_frame(conn))
        conn.sendall(_server_frame({"type": "auth_ok"}))
        received.append(_read_client_frame(conn))
        reply = {"id": 1, "type": "result", "success": True, "result": result}
        conn.sendall(_server_frame(reply))


def test_read_http_settings_speaks_websocket_the_way_ha_answers():
    stable = {
        "trusted_proxies": sorted(EXPECTED),
        "use_x_forwarded_for": True,
        "ip_ban_enabled": True,
    }
    received: list = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        result = {"stable": stable, "pending": None}
        server = threading.Thread(target=_serve_once, args=(listener, result, received))
        server.start()
        live = ha_http.read_http_settings("http://127.0.0.1:%d" % port, "tok")
        server.join(timeout=5)
    assert live == GOOD
    assert received == [
        {"type": "auth", "access_token": "tok"},
        {"id": 1, "type": "http/config"},
    ]


def test_a_store_missing_a_range_turns_the_row_red(cfg):
    cfg = replace(cfg, HA_TOKEN="tok", HA_TRUSTED_PROXIES_EXPECTED=EXPECTED)
    ok, msg = ha_http.ha_trusted_proxies(cfg, read=lambda url, token: GOOD)
    assert ok, msg
    pod_only = replace(GOOD, trusted_proxies=frozenset([POD]))
    ok, msg = ha_http.ha_trusted_proxies(cfg, read=lambda url, token: pod_only)
    assert not ok
    assert "missing 104.16.0.0/13" in msg


def test_a_read_that_fails_is_down_and_unverified(cfg):
    cfg = replace(cfg, HA_TOKEN="tok", HA_TRUSTED_PROXIES_EXPECTED=EXPECTED)

    def boom(url, token):
        raise RuntimeError("connection refused")

    ok, msg = ha_http.ha_trusted_proxies(cfg, read=boom)
    assert not ok
    assert "unverified" in msg and "connection refused" in msg


def test_the_rendered_expected_list_is_the_pod_cidr_plus_cloudflare_ips(cfg):
    assert POD in cfg.HA_TRUSTED_PROXIES_EXPECTED
    assert cfg.CLOUDFLARE_IPS_EXPECTED < cfg.HA_TRUSTED_PROXIES_EXPECTED
    assert cfg.HA_TRUSTED_PROXIES_EXPECTED - cfg.CLOUDFLARE_IPS_EXPECTED == {POD}


def _notice(
    domain: str, issue_id: str, *, ignored: bool = False, concerns: str | None = None
) -> dict:
    return {
        "domain": domain,
        "issue_domain": concerns,
        "issue_id": issue_id,
        "ignored": ignored,
    }


def _repairs_over_a_socket(cfg, result: dict) -> tuple[ha_http.CheckResult, list]:
    received: list = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        url = "http://127.0.0.1:%d" % listener.getsockname()[1]
        server = threading.Thread(target=_serve_once, args=(listener, result, received))
        server.start()
        verdict = ha_http.ha_repairs(replace(cfg, HA_URL=url, HA_TOKEN="tok"))
        server.join(timeout=5)
    return verdict, received


def test_an_open_repairs_notice_turns_the_row_red_and_is_named(cfg):
    notices = [
        _notice("homeassistant", "deprecated_yaml", concerns="hue"),
        _notice("zha", "old_radio"),
    ]
    verdict, received = _repairs_over_a_socket(cfg, {"issues": notices})
    assert received[1] == {"id": 1, "type": "repairs/list_issues"}
    assert not verdict.ok
    assert verdict.details == ("hue: deprecated_yaml", "zha: old_radio")
    assert "hue: deprecated_yaml, zha: old_radio" in verdict.msg


def test_an_ignored_repairs_notice_leaves_the_row_up(cfg):
    notices = [_notice("zha", "old_radio", ignored=True)]
    verdict, _ = _repairs_over_a_socket(cfg, {"issues": notices})
    assert verdict.ok, verdict.msg


@pytest.mark.parametrize(
    "result",
    [{}, {"issues": None}, {"issues": [{"domain": "zha", "issue_id": "old_radio"}]}],
    ids=["no_list", "null_list", "notice_without_ignored"],
)
def test_a_repairs_answer_of_another_shape_is_down_not_empty(cfg, result: dict):
    verdict, _ = _repairs_over_a_socket(cfg, result)
    assert not verdict.ok
    assert "unverified" in verdict.msg
    assert verdict.details == ()
