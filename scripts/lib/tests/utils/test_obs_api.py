"""obs_api: the Prometheus/Loki client probe.py, postflight and homelab-mcp share.

The URL builders keep their tests in test_probe.py. What lives here
is what only homelab-mcp's copy exercises: the trailing window, the urllib transport, and the
import that has to succeed with no `scripts/` on the path.
"""

import json
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lib import obs_api
from lib import proc_testing

NOW = 1_700_000_000.0


def test_trailing_window_ends_at_now_and_spans_the_request():
    start, end = obs_api.trailing_window_ns(24 * 3600, NOW)
    assert end == int(NOW * 1e9)
    assert end - start == 24 * 3600 * 10**9


def test_trailing_window_accepts_a_fractional_span():
    start, end = obs_api.trailing_window_ns(0.5 * 3600, NOW)
    assert end - start == 1800 * 10**9


@pytest.mark.parametrize("seconds", [0, -1])
def test_trailing_window_rejects_a_nonpositive_span(seconds):
    with pytest.raises(ValueError, match="window must be positive"):
        obs_api.trailing_window_ns(seconds, NOW)


@pytest.fixture
def server():
    """A loopback HTTP server: `/ok` answers JSON, anything else a 500."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path.startswith("/ok")
            body = json.dumps({"path": self.path}).encode() if ok else b"boom"
            self.send_response(200 if ok else 500)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_get_json_parses_a_2xx_body(server):
    url = obs_api.prom_query_url(f"{server}/ok", "up == 0")
    assert obs_api.get_json(url, timeout=5) == {
        "path": "/ok/api/v1/query?query=up+%3D%3D+0"
    }


def test_get_json_raises_on_a_5xx(server):
    with pytest.raises(urllib.error.HTTPError) as caught:
        obs_api.get_json(f"{server}/fail", timeout=5)
    assert caught.value.code == 500
    caught.value.close()


def _import_flat(directory: Path):
    """`import obs_api` with `directory` as the only first-party sys.path entry, as in the image.

    homelab-mcp's image carries obs_api.py flat at /app, with no `scripts/` beside it and only
    the standard library. `-I` drops the cwd, PYTHONPATH and user site. `-S` skips
    site-packages, whose editable-install `.pth` would put `scripts/` on the path.
    """
    return proc_testing.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(directory)!r}); import obs_api",
        ]
    )


def test_imports_with_only_its_own_directory_on_the_path(tmp_path):
    """A first-party import here passes every host-side test and crashes the pod at start."""
    (tmp_path / "obs_api.py").write_text(Path(obs_api.__file__).read_text())
    out = _import_flat(tmp_path)
    assert out.returncode == 0, out.stderr


def test_a_first_party_import_fails_the_flat_import(tmp_path):
    """Red-proof: the flat import cannot reach a module under `scripts/`."""
    source = Path(obs_api.__file__).read_text()
    (tmp_path / "obs_api.py").write_text("from lib import git\n" + source)
    out = _import_flat(tmp_path)
    assert out.returncode != 0
    assert "No module named 'lib'" in out.stderr, out.stderr
