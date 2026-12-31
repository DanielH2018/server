"""`plan()`: which request each streaming subcommand makes, and what of its body is printed.

`plan()` decides which host a subcommand asks and which URL it builds, without making the
request, so these are the tests that catch a subcommand pointed at the wrong host or built
with the wrong query — the class of bug that returns a confident answer about the wrong thing.

`plan()` takes the namespace probe.py parsed, so each test parses its argv with `_parse` first.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_curl_pipeline.py
"""

import pytest

from diagnostics import probe
from diagnostics.probe_lib import curl_pipeline, subcommands
from lib import estate
from lib import observability


def _parse(argv):
    return subcommands.build_parser().parse_args(argv)


def _fake_cluster_ip():
    return "10.43.0.99"


_PROMETHEUS_PIN = "prometheus.example:443:10.0.0.240"
_LOKI_PIN = "loki-homelab.example:443:10.0.0.240"


@pytest.mark.parametrize(
    ("argv", "url", "pin"),
    [
        pytest.param(
            ["metric", "up == 0"],
            "https://prometheus.example/api/v1/query?query=up+%3D%3D+0",
            _PROMETHEUS_PIN,
            id="metric-encodes-its-promql",
        ),
        pytest.param(
            ["targets"],
            "https://prometheus.example/api/v1/targets",
            _PROMETHEUS_PIN,
            id="targets-asks-prometheus",
        ),
        pytest.param(
            ["loki-labels"],
            "https://loki-homelab.example/loki/api/v1/labels",
            _LOKI_PIN,
            id="loki-labels-asks-homelab-by-default",
        ),
        pytest.param(
            ["loki-query", '{job="x"}', "--limit", "50"],
            "https://loki-homelab.example/loki/api/v1/query_range"
            "?query=%7Bjob%3D%22x%22%7D&limit=50",
            _LOKI_PIN,
            id="loki-query-encodes-its-logql-and-sends-its-limit",
        ),
        pytest.param(
            ["loki-query", '{job="x"}', "--loki", "observability"],
            "http://10.43.0.99:3100/loki/api/v1/query_range"
            "?query=%7Bjob%3D%22x%22%7D&limit=100",
            None,
            id="loki-query-passes-its-store-on",
        ),
        pytest.param(
            ["loki-labels", "--loki", "observability"],
            "http://10.43.0.99:3100/loki/api/v1/labels",
            None,
            id="loki-labels-passes-its-store-on",
        ),
    ],
)
def test_plan_asks_the_right_backend_for_the_right_url(
    fake_k8s_endpoint, argv, url, pin
):
    stages = curl_pipeline.plan(_parse(argv), fake_k8s_endpoint, _fake_cluster_ip)
    wait = 60 if argv[0] == "loki-query" else observability.DEFAULT_TIMEOUT
    assert stages == [observability.curl_argv(url, timeout=wait, resolve=pin)]


def test_plan_loki_query_until_and_timeout_reach_the_argv(fake_k8s_endpoint):
    stages = curl_pipeline.plan(
        _parse(
            ["loki-query", "up", "--since", "2d", "--until", "1d", "--timeout", "90"]
        ),
        fake_k8s_endpoint,
    )
    assert stages[0][stages[0].index("--max-time") + 1] == "90"
    assert "&end=" in stages[0][-1] and "&start=" in stages[0][-1]


@pytest.mark.parametrize(
    ("argv", "connect", "servername"),
    [
        (["cert", "home.example"], "home.example:443", "home.example"),
        (
            ["cert", "10.0.0.161:8443", "--sni", "home.example"],
            "10.0.0.161:8443",
            "home.example",
        ),
    ],
    ids=["port-and-sni-default-to-the-host", "an-explicit-port-and-sni-are-used"],
)
def test_plan_cert_decodes_the_cert_the_target_serves_for_the_sni(
    argv, connect, servername
):
    s_client, x509 = curl_pipeline.plan(_parse(argv))
    assert s_client[:2] == ["openssl", "s_client"]
    assert s_client[s_client.index("-connect") + 1] == connect
    assert s_client[s_client.index("-servername") + 1] == servername
    assert x509[:2] == ["openssl", "x509"]


def test_plan_routes_bare_claude_code_selector_to_observability(
    fake_k8s_endpoint, capsys
):
    # The issue's own verify-by command, with no --loki: it must return lines, not a refusal.
    stages = curl_pipeline.plan(
        _parse(
            ["loki-query", '{service_name="claude-code"} | event_name="tool_decision"']
        ),
        fake_k8s_endpoint,
        _fake_cluster_ip,
    )
    assert stages[0][-1].startswith("http://10.43.0.99:3100/loki/api/v1/query_range?")
    assert "observability" in capsys.readouterr().err


_TORZNAB_JSON = (
    '{"values": [["1", "Torznab failed: http://prowlarr:9696/21/api?apikey='
    + "f" * 32
    + '&t=search"]]}'
)


def test_loki_query_json_prints_a_redacted_body(capfd):
    argv = ["loki-query", '{app="sonarr"}', "--json"]
    assert probe.main(argv, plan=lambda ns: [["printf", "%s", _TORZNAB_JSON]]) == 0
    out = capfd.readouterr().out
    assert "f" * 32 not in out
    assert "apikey=<redacted>&t=search" in out


def test_a_t2_session_reads_a_route_as_plain_http_through_its_proxy(monkeypatch):
    """A T2 session's squid admits the in-cluster reads only as plain HTTP, with no VIP pin."""
    host = f"prometheus.local.{estate.domain()}"
    monkeypatch.delenv(observability.VIA_PROXY_ENV, raising=False)
    assert observability.k8s_endpoint("prometheus") == (
        f"https://{host}",
        f"{host}:443:{estate.metallb_vip()}",
    )
    monkeypatch.setenv(observability.VIA_PROXY_ENV, "1")
    assert observability.k8s_endpoint("prometheus") == (f"http://{host}", None)
