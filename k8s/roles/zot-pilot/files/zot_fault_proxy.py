"""zot-pilot's fault upstream: relays to ghcr.io and breaks blob transfers on purpose.

Each listening port is one row of the pilot's fault table, and zot-pilot's sync config names
each port as a separate upstream under its own destination prefix (`cut3/`, `expire/`, ...).
A port relays every request to ghcr.io, with three edits:

- A 401 challenge's realm names this port's `/token`. That endpoint fetches ghcr.io's token
  and answers with a local token of its own, so the port decides when a token stops working.
- A blob GET is answered here: the port follows ghcr.io's 307 to the signed URL itself, so a
  cut lands on the client's connection rather than on a CDN the client reaches directly.
- The first `cuts` GETs of each blob of at least `MIN_CUT_BYTES` close the connection
  halfway through the body. With `expire_s`, the transfer stalls until the token it started
  with has expired, then cuts. With `revoke`, the token is refused from the moment the blob
  GET starts, although the token response stated 300 s.

Standard library only, because it runs in the stock python image from a ConfigMap.
"""

import argparse
import http.client
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import urljoin, urlsplit

REPO_PATH = re.compile(r"^/v2/(?P<repo>.+)/(?:manifests|blobs|tags)/")
BLOB = re.compile(r"^/v2/(?P<repo>.+)/blobs/(?P<digest>sha256:[0-9a-f]{64})$")
REALM = re.compile(r'realm="([^"]*)"', re.IGNORECASE)
FORWARDED = ("Accept", "User-Agent", "Range")
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
}
MIN_CUT_BYTES = 1 << 20
STATED_TTL_S = 300
CHUNK = 1 << 16


def request(
    url: str, headers: dict[str, str], timeout: float, method: str = "GET"
) -> http.client.HTTPResponse:
    """Send one request without following a redirect; the caller closes the response."""
    parts = urlsplit(url)
    cls = (
        http.client.HTTPSConnection
        if parts.scheme == "https"
        else http.client.HTTPConnection
    )
    conn = cls(parts.netloc, timeout=timeout)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    conn.request(method, target, headers={**headers, "Connection": "close"})
    resp = conn.getresponse()
    if conn.sock is not None:
        conn.sock.close()
        conn.sock = None
    return resp


class Tokens:
    """Local tokens, each standing for one upstream token, which this port can expire or revoke."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, tuple[str, float]] = {}

    def mint(self, upstream: str, ttl_s: float) -> str:
        local = secrets.token_hex(16)
        with self._lock:
            self._held[local] = (upstream, time.monotonic() + ttl_s)
        return local

    def upstream(self, local: str) -> str | None:
        """The upstream token `local` stands for, or None once it expired or was revoked."""
        with self._lock:
            held = self._held.get(local)
        if held is None or time.monotonic() >= held[1]:
            return None
        return held[0]

    def revoke(self, local: str) -> None:
        with self._lock:
            self._held.pop(local, None)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def port(self) -> "FaultPort":
        return cast("FaultPort", self.server)

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(f"zot-fault:{self.port.server_address[1]}: {format % args}\n")

    def _local_token(self) -> str:
        return self.headers.get("Authorization", "").removeprefix("Bearer ")

    def _upstream_headers(self) -> dict[str, str] | None:
        """The headers to send upstream, or None when the client's token no longer works."""
        # regclient sends one Accept line per media type; ghcr.io 404s a manifest whose type is absent.
        headers = {
            k: ", ".join(values)
            for k in FORWARDED
            if (values := self.headers.get_all(k))
        }
        if local := self._local_token():
            upstream = self.port.tokens.upstream(local)
            if upstream is None:
                return None
            headers["Authorization"] = f"Bearer {upstream}"
        return headers

    def _here(self) -> str:
        return self.headers.get("Host") or "127.0.0.1:%d" % self.port.server_address[1]

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_GET(self) -> None:
        self._handle("GET")

    def _handle(self, method: str) -> None:
        if urlsplit(self.path).path == "/token":
            self._token()
            return
        headers = self._upstream_headers()
        if headers is None:
            self._challenge()
            return
        match = BLOB.match(self.path)
        try:
            if method == "GET" and match:
                self._blob(match["digest"], headers)
            else:
                with request(
                    self.port.upstream + self.path,
                    headers,
                    self.port.read_timeout,
                    method,
                ) as resp:
                    self._copy(resp, method)
        except OSError as err:
            self.log_message("upstream failed for %s: %s", self.path, err)
            self.close_connection = True

    def _challenge(self) -> None:
        match = REPO_PATH.match(self.path)
        scope = f',scope="repository:{match["repo"]}:pull"' if match else ""
        self.send_response(401)
        self.send_header(
            "WWW-Authenticate",
            f'Bearer realm="http://{self._here()}/token",service="ghcr.io"{scope}',
        )
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _token(self) -> None:
        query = urlsplit(self.path).query
        with request(
            f"{self.port.upstream}/token?{query}", {}, self.port.read_timeout
        ) as resp:
            body = resp.read()
            if resp.status != 200:
                self._copy_body(resp, body)
                return
        upstream = json.loads(body).get("token")
        ttl = self.port.expire_s or float("inf")
        local = self.port.tokens.mint(upstream, ttl)
        stated = int(self.port.expire_s or STATED_TTL_S)
        answer = json.dumps(
            {"token": local, "access_token": local, "expires_in": stated}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def _copy(self, resp: http.client.HTTPResponse, method: str) -> None:
        self._copy_body(resp, b"" if method == "HEAD" else resp.read(), method)

    def _copy_body(
        self, resp: http.client.HTTPResponse, body: bytes, method: str = "GET"
    ) -> None:
        self.send_response(resp.status, resp.reason)
        for key, value in resp.getheaders():
            lower = key.lower()
            if lower == "www-authenticate":
                value = REALM.sub(f'realm="http://{self._here()}/token"', value)
            if lower not in HOP_BY_HOP and lower != "content-length":
                self.send_header(key, value)
        length = resp.getheader("Content-Length") if method == "HEAD" else len(body)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()
        self.wfile.write(body)

    def _blob(self, digest: str, headers: dict[str, str]) -> None:
        resp = request(self.port.upstream + self.path, headers, self.port.read_timeout)
        if resp.status in (301, 302, 303, 307, 308):
            location = urljoin(
                self.port.upstream + self.path, resp.getheader("Location", "")
            )
            resp.close()
            signed = {k: v for k, v in headers.items() if k != "Authorization"}
            resp = request(location, signed, self.port.read_timeout)
        with resp:
            if resp.status not in (200, 206):
                self._copy(resp, "GET")
                return
            self._stream(digest, resp)

    def _stream(self, digest: str, resp: http.client.HTTPResponse) -> None:
        length = int(resp.getheader("Content-Length", "0"))
        attempt = self.port.attempt(digest)
        cut = attempt <= self.port.cuts and length >= MIN_CUT_BYTES
        if self.port.revoke and (local := self._local_token()):
            self.port.tokens.revoke(local)
        self.send_response(resp.status)
        for key in ("Content-Type", "Content-Range"):
            if value := resp.getheader(key):
                self.send_header(key, value)
        self.send_header("Docker-Content-Digest", digest)
        self.send_header("Content-Length", str(length))
        self.end_headers()
        stop = length // 2 if cut else length
        sent = 0
        while sent < stop:
            chunk = resp.read(min(CHUNK, stop - sent))
            if not chunk:
                break
            self.wfile.write(chunk)
            sent += len(chunk)
        if cut:
            if self.port.expire_s:
                self.wfile.flush()
                time.sleep(self.port.expire_s + 2)
            self.log_message(
                "cut %s attempt %d at byte %d/%d", digest, attempt, sent, length
            )
            self.close_connection = True
        elif attempt > 1:
            self.log_message("served %s whole on attempt %d", digest, attempt)


class FaultPort(ThreadingHTTPServer):
    """One fault mode on one port.

    Attributes:
        upstream: The registry origin every request is relayed to.
        cuts: How many GETs of each large blob are cut halfway.
        expire_s: When set, tokens state and keep this lifetime, and a cut waits it out.
        revoke: When True, a blob GET revokes the token it carried.
        read_timeout: The socket timeout for each upstream connection, in seconds.
    """

    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        upstream: str,
        cuts: int = 0,
        expire_s: float = 0,
        revoke: bool = False,
        read_timeout: float = 60,
    ) -> None:
        super().__init__(address, Handler)
        self.upstream = upstream.rstrip("/")
        self.cuts, self.expire_s, self.revoke = cuts, expire_s, revoke
        self.read_timeout = read_timeout
        self.tokens = Tokens()
        self._attempts: dict[str, int] = {}
        self._lock = threading.Lock()

    def attempt(self, digest: str) -> int:
        """Count a GET of `digest` and return which attempt it is, from 1."""
        with self._lock:
            self._attempts[digest] = self._attempts.get(digest, 0) + 1
            return self._attempts[digest]


def main() -> None:
    argparse.ArgumentParser(
        description="Relay a registry to ghcr.io on several ports, each breaking blob transfers "
        "one way.",
        epilog="Configured by environment: MODES (required, a JSON list of {port, cuts, "
        "expire_s, revoke}), LISTEN_HOST (127.0.0.1) and UPSTREAM (https://ghcr.io).",
    ).parse_args()
    upstream = os.environ.get("UPSTREAM", "https://ghcr.io")
    host = os.environ.get("LISTEN_HOST", "127.0.0.1")
    ports = [
        FaultPort((host, mode.pop("port")), upstream, **mode)
        for mode in json.loads(os.environ["MODES"])
    ]
    for port in ports[1:]:
        threading.Thread(target=port.serve_forever, daemon=True).start()
    ports[0].serve_forever()


if __name__ == "__main__":
    main()
