"""Tests for the bazarr-providers-check CronJob's entry point.

`run` takes the API read as `fetch`, so each case drives the verdict mapping with a stand-in.
"""

import http.server
import json
import threading
import urllib.error
from typing import ClassVar

import providers_check
import pytest

_ENV = {
    "BAZARR_URL": "http://bazarr:6767",
    "BAZARR_API_KEY_HEADER": "X-API-KEY: k3y",
    "BAZARR_EXPECTED_PROVIDERS": "gestdown,opensubtitlescom",
}


def _run(env, fetch) -> tuple[int, list[str]]:
    lines: list[str] = []
    return providers_check.run(env, fetch=fetch, emit=lines.append), lines


def test_matching_providers_exit_zero_with_the_ok_line() -> None:
    code, lines = _run(_ENV, lambda url, header: {"opensubtitlescom", "gestdown"})
    assert code == 0
    assert lines == [
        "bazarr-providers-check: ok: 2 providers match: gestdown, opensubtitlescom"
    ]


def test_drift_names_both_directions_and_is_not_a_failure() -> None:
    code, lines = _run(_ENV, lambda url, header: {"gestdown", "jimaku"})
    assert code == 0
    assert lines == [
        "bazarr-providers-check: DRIFT: expected but not enabled: opensubtitlescom; "
        "enabled but not expected: jimaku"
    ]


def test_an_unreachable_api_fails_the_job() -> None:
    def fetch(url, header):
        raise urllib.error.URLError("refused")

    code, lines = _run(_ENV, fetch)
    assert code == 1
    assert lines[0].startswith(
        "bazarr-providers-check: cannot read providers: URLError"
    )


def test_a_missing_setting_is_refused_without_calling_the_api() -> None:
    calls: list[str] = []
    env = {**_ENV, "BAZARR_EXPECTED_PROVIDERS": ""}
    code, lines = _run(env, lambda url, header: calls.append(url) or set())
    assert (code, calls) == (2, [])
    assert lines[0].startswith("bazarr-providers-check: BAZARR_URL")


class _Settings(http.server.BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str | None]]] = []

    def do_GET(self) -> None:
        self.seen.append((self.path, self.headers.get("X-API-KEY")))
        body = json.dumps({"general": {"enabled_providers": ["gestdown"]}}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return None


def test_fetch_sends_the_key_header_and_reads_the_enabled_providers() -> None:
    _Settings.seen = []
    server = http.server.HTTPServer(("127.0.0.1", 0), _Settings)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        enabled = providers_check.fetch_enabled_providers(
            f"http://127.0.0.1:{server.server_port}", "X-API-KEY: k3y"
        )
    finally:
        server.shutdown()
        server.server_close()
    assert enabled == {"gestdown"}
    assert _Settings.seen == [("/api/system/settings", "k3y")]


@pytest.mark.parametrize(
    "body",
    [{}, {"general": None}, {"general": {"enabled_providers": "gestdown"}}],
)
def test_a_body_without_a_provider_list_is_rejected(body) -> None:
    with pytest.raises(ValueError, match="enabled_providers"):
        providers_check.parse_enabled_providers(body)
