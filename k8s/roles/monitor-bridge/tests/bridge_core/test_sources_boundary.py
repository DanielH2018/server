"""The live `bridge.sources.Sources` sends each query to the endpoint its method names."""

import io
import json
import urllib.parse

import pytest

from bridge.sources import Sources


_VECTOR = {
    "status": "success",
    "data": {"result": [{"metric": {"job": "node"}, "value": [0, "2"]}]},
}


@pytest.mark.parametrize(
    ("call", "body", "path", "query", "expected"),
    [
        (lambda s: s.prom_scalar("up"), _VECTOR, "/api/v1/query", {"query": "up"}, 2.0),
        (
            lambda s: s.prom_vector("up"),
            _VECTOR,
            "/api/v1/query",
            {"query": "up"},
            [({"job": "node"}, 2.0)],
        ),
        (
            lambda s: s.loki_count('{job="x"}', "5m"),
            _VECTOR,
            "/loki/api/v1/query",
            {"query": 'sum(count_over_time({job="x"}[5m]))'},
            2.0,
        ),
        (
            lambda s: s.get_json("http://api.test/x?a=1"),
            {"ok": 1},
            "/x",
            {"a": "1"},
            {"ok": 1},
        ),
    ],
)
def test_the_live_sources_query_the_endpoint_each_method_names(
    cfg, call, body, path, query, expected
):
    """FakeSources overrides every method, so no other test runs these delegations.

    A swapped argument (selector for window, limit for window_s) type-checks and passes the
    whole suite while the pod queries nonsense.
    """
    sent, opener = _fake_opener(body)
    assert call(Sources(cfg, opener=opener)) == expected
    url = urllib.parse.urlsplit(sent[0].full_url)
    assert url.path.endswith(path)
    params = dict(urllib.parse.parse_qsl(url.query))
    assert query.items() <= params.items(), params


def test_the_live_post_json_sends_the_payload(cfg):
    sent, opener = _fake_opener({"ok": 1})
    assert Sources(cfg, opener=opener).post_json(
        "http://api.test/p", {"a": 1}, {"X-K": "v"}
    ) == {"ok": 1}
    assert sent[0].get_method() == "POST"
    assert json.loads(sent[0].data) == {"a": 1}
    assert sent[0].get_header("X-k") == "v"


def _fake_opener(body):
    """An opener answering every request with `body` as JSON, and the list it records them in."""
    sent = []

    def opener(req, timeout=None):
        sent.append(req)
        return io.BytesIO(json.dumps(body).encode())

    return sent, opener
