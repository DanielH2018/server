"""The Loki reads the server's tools send: an explicit window, and which Claude streams.

The image carries `obs_api` flat beside app.py. Here a copy of the repo module takes the
image's bare name, with `get_json` replaced by a recorder, so a test can read which queries
the tools send.

Run: uv run pytest k8s/roles/homelab-mcp/tests/test_loki_reads.py
"""

import importlib
import re
import sys
import types
from urllib.parse import parse_qs, urlsplit

import pytest

from lib import obs_api


@pytest.fixture
def app(monkeypatch):
    seen: list[str] = []
    recorder = types.ModuleType("obs_api")
    vars(recorder).update(
        vars(obs_api), seen=seen, get_json=lambda url: seen.append(url) or {}
    )
    monkeypatch.setitem(sys.modules, "obs_api", recorder)
    monkeypatch.setenv("HOMELAB_MCP_TOKEN", "t" * 32)
    sys.modules.pop("app", None)
    yield importlib.import_module("app")
    sys.modules.pop("app", None)


def test_a_loki_read_sends_an_explicit_backward_window(app):
    """Loki answers an unbounded query_range from its last hour only, so older rows vanish."""
    app.query_logs('{job="x"}', limit=5, hours=2.0)
    (url,) = app.obs_api.seen
    assert url.startswith(f"{app.LOKI}/loki/api/v1/query_range?")
    assert "start=" in url and "end=" in url and "direction=backward" in url


def test_claude_cost_sums_api_request_events_in_the_observability_loki(
    app, monkeypatch
):
    """The cost counter's live series drop each finished session; every event keeps its cost."""
    monkeypatch.setattr(app, "CLAUDE_LOKI", "http://claude-loki:3100")
    usage = app.claude_code_usage()
    instant = "http://claude-loki:3100/loki/api/v1/query?"
    queries = {
        parse_qs(urlsplit(url).query)["query"][0]
        for url in app.obs_api.seen
        if url.startswith(instant)
    }
    assert queries == {
        f"sum({app._CLAUDE_COST_7D})",
        f"sum by (model) ({app._CLAUDE_COST_7D})",
    }
    assert "| event_name=`api_request` | unwrap cost_usd [7d]" in app._CLAUDE_COST_7D
    assert {"cost_usd_estimated_7d", "cost_by_model_usd_7d"} <= usage.keys()


@pytest.mark.parametrize("service", ["claude-code", "claude-code-desktop"])
def test_every_claude_loki_read_selects_the_cli_and_the_desktop_app(
    app, monkeypatch, service
):
    monkeypatch.setattr(app, "CLAUDE_LOKI", "http://claude-loki:3100")
    app.claude_code_usage()
    app.claude_code_events()
    queries = [
        parse_qs(urlsplit(url).query)["query"][0]
        for url in app.obs_api.seen
        if url.startswith(app.CLAUDE_LOKI)
    ]
    assert len(queries) == 3
    for query in queries:
        selector = re.search(r'service_name=~?"([^"]+)"', query)
        assert selector and re.fullmatch(selector[1], service), query
