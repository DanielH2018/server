"""zot-pilot's fault upstream breaks transfers the way the pilot's fault table says, and only that way.

A fake ghcr.io stands upstream: a token realm, a manifest, and a blob GET that answers 307 to
a signed path. A client reads through one fault port as zot's sync does.

Run: uv run pytest k8s/roles/zot-pilot/tests/test_zot_fault_proxy.py
"""

import hashlib
import http.client
import json
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import urlsplit

import pytest

import zot_fault_proxy

BLOB_DATA = bytes(range(256)) * 8192  # 2 MiB, above MIN_CUT_BYTES
DIGEST = "sha256:" + hashlib.sha256(BLOB_DATA).hexdigest()
BLOB_PATH = f"/v2/danielh2018/nut/blobs/{DIGEST}"
MANIFEST_PATH = "/v2/danielh2018/nut/manifests/latest"
MANIFEST = b'{"schemaVersion":2}'
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
UPSTREAM_TOKEN = "ghcr-token"


class _GhcrHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", **headers: str) -> None:
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        here = f"http://127.0.0.1:{cast(ThreadingHTTPServer, self.server).server_port}"
        path = urlsplit(self.path).path
        if path == "/token":
            self._send(200, json.dumps({"token": UPSTREAM_TOKEN}).encode())
        elif path.startswith("/signed/"):
            start = int(self.headers.get("Range", "bytes=0-")[6:].split("-")[0])
            if not start:
                self._send(200, BLOB_DATA)
                return
            end = f"{len(BLOB_DATA) - 1}/{len(BLOB_DATA)}"
            self._send(206, BLOB_DATA[start:], Content_Range=f"bytes {start}-{end}")
        elif self.headers.get("Authorization") != f"Bearer {UPSTREAM_TOKEN}":
            challenge = f'Bearer realm="{here}/token",service="ghcr.io",scope="x"'
            self._send(401, b"{}", WWW_Authenticate=challenge)
        elif path == BLOB_PATH:
            self._send(307, Location=f"{here}/signed/{DIGEST}")
        elif path == MANIFEST_PATH:
            accept = self.headers.get("Accept")
            if accept is not None and MANIFEST_TYPE not in accept:
                self._send(404, b"{}")
            else:
                self._send(200, MANIFEST)
        else:
            self._send(404, b"{}")


@contextmanager
def _serving[S: ThreadingHTTPServer](server: S) -> Generator[S]:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def ghcr() -> Generator[ThreadingHTTPServer]:
    with _serving(ThreadingHTTPServer(("127.0.0.1", 0), _GhcrHandler)) as server:
        yield server


@contextmanager
def _port(ghcr: ThreadingHTTPServer, **mode) -> Generator[zot_fault_proxy.FaultPort]:
    upstream = f"http://127.0.0.1:{ghcr.server_address[1]}"
    with _serving(
        zot_fault_proxy.FaultPort(("127.0.0.1", 0), upstream, **mode)
    ) as port:
        yield port


def _get(
    port, path: str, token: str = "", **extra: str
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port.server_address[1], timeout=10)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    conn.request("GET", path, headers={**headers, **extra})
    resp = conn.getresponse()
    try:
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


def _token(port) -> str:
    status, headers, _ = _get(port, MANIFEST_PATH)
    assert status == 401
    match = zot_fault_proxy.REALM.search(headers["WWW-Authenticate"])
    assert match
    realm = match[1]
    assert urlsplit(realm).netloc == f"127.0.0.1:{port.server_address[1]}"
    _, _, body = _get(port, urlsplit(realm).path + "?scope=x")
    return json.loads(body)["token"]


def test_a_manifest_passes_through_on_the_ports_own_token(ghcr):
    with _port(ghcr) as port:
        token = _token(port)
        assert token != UPSTREAM_TOKEN
        assert _get(port, MANIFEST_PATH, token)[::2] == (200, MANIFEST)


def test_every_accept_line_reaches_upstream(ghcr):
    # regclient lists the index type first, on its own line, as a child manifest's request does.
    with _port(ghcr) as port:
        token = _token(port)
        conn = http.client.HTTPConnection("127.0.0.1", port.server_port, timeout=10)
        conn.putrequest("GET", MANIFEST_PATH)
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Accept", INDEX_TYPE)
        conn.putheader("Accept", MANIFEST_TYPE)
        conn.endheaders()
        resp = conn.getresponse()
        try:
            assert (resp.status, resp.read()) == (200, MANIFEST)
        finally:
            conn.close()


def test_a_blob_is_cut_halfway_on_its_first_cuts_gets_then_served_whole(ghcr):
    with _port(ghcr, cuts=2) as port:
        token = _token(port)
        for _ in range(2):
            with pytest.raises(http.client.IncompleteRead) as cut:
                _get(port, BLOB_PATH, token)
            assert cut.value.partial == BLOB_DATA[: len(BLOB_DATA) // 2]
        assert _get(port, BLOB_PATH, token)[::2] == (200, BLOB_DATA)


def test_a_resume_after_a_cut_is_cut_halfway_through_what_remains(ghcr):
    # regclient resumes a short read with Range, so each cut costs it one retry, not a refetch.
    half = len(BLOB_DATA) // 2
    with _port(ghcr, cuts=2) as port:
        token = _token(port)
        with pytest.raises(http.client.IncompleteRead):
            _get(port, BLOB_PATH, token)
        with pytest.raises(http.client.IncompleteRead) as cut:
            _get(port, BLOB_PATH, token, Range=f"bytes={half}-")
        assert cut.value.partial == BLOB_DATA[half : half + half // 2]
        status, headers, body = _get(port, BLOB_PATH, token, Range=f"bytes={half}-")
        assert (status, body) == (206, BLOB_DATA[half:])
        assert headers["Content-Range"].startswith(f"bytes {half}-")


def test_an_expired_token_is_refused_with_a_challenge(ghcr):
    with _port(ghcr, expire_s=0.2) as port:
        token = _token(port)
        assert _get(port, MANIFEST_PATH, token)[0] == 200
        time.sleep(0.3)
        status, headers, _ = _get(port, MANIFEST_PATH, token)
        assert status == 401
        assert 'scope="repository:danielh2018/nut:pull"' in headers["WWW-Authenticate"]


def test_a_blob_get_revokes_its_token_before_the_stated_expiry(ghcr):
    with _port(ghcr, revoke=True) as port:
        token = _token(port)
        assert _get(port, BLOB_PATH, token)[::2] == (200, BLOB_DATA)
        assert _get(port, MANIFEST_PATH, token)[0] == 401
