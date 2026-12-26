"""`plan()` and `cert_stages()`: which request each streaming subcommand makes.

`plan()` decides which host a subcommand asks and which URL it builds, without making the
request, so these are the tests that catch a subcommand pointed at the wrong host or built
with the wrong query — the class of bug that returns a confident answer about the wrong thing.

`plan()` takes the namespace probe.py parsed, so each test parses its argv with `_parse` first.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_curl_pipeline.py
"""

from diagnostics.probe_lib import curl_pipeline, subcommands
from lib import estate
from lib import observability
from lib import obs_api


def _parse(argv):
    return subcommands.build_parser().parse_args(argv)


def test_plan_metric_uses_cluster_prometheus_route(fake_k8s_endpoint):
    stages = curl_pipeline.plan(_parse(["metric", "up == 0"]), fake_k8s_endpoint)
    assert stages == [
        observability.curl_argv(
            "https://prometheus.example/api/v1/query?query=up+%3D%3D+0",
            resolve="prometheus.example:443:10.0.0.240",
        )
    ]


def test_plan_targets_uses_cluster_prometheus_route(fake_k8s_endpoint):
    stages = curl_pipeline.plan(_parse(["targets"]), fake_k8s_endpoint)
    assert stages == [
        observability.curl_argv(
            "https://prometheus.example/api/v1/targets",
            resolve="prometheus.example:443:10.0.0.240",
        )
    ]


def test_plan_loki_labels_uses_cluster_endpoint_with_vip_pin(fake_k8s_endpoint):
    stages = curl_pipeline.plan(_parse(["loki-labels"]), fake_k8s_endpoint)
    assert stages == [
        observability.curl_argv(
            "https://loki-homelab.example/loki/api/v1/labels",
            resolve="loki-homelab.example:443:10.0.0.240",
        )
    ]


def test_plan_loki_query_with_limit(fake_k8s_endpoint):
    stages = curl_pipeline.plan(
        _parse(["loki-query", '{job="x"}', "--limit", "50"]), fake_k8s_endpoint
    )
    assert stages == [
        observability.curl_argv(
            obs_api.loki_query_url("https://loki-homelab.example", '{job="x"}', 50),
            resolve="loki-homelab.example:443:10.0.0.240",
        )
    ]


def test_plan_loki_query_until_and_timeout_reach_the_argv(fake_k8s_endpoint):
    stages = curl_pipeline.plan(
        _parse(
            ["loki-query", "up", "--since", "2d", "--until", "1d", "--timeout", "90"]
        ),
        fake_k8s_endpoint,
    )
    assert stages[0][stages[0].index("--max-time") + 1] == "90"
    assert "&end=" in stages[0][-1] and "&start=" in stages[0][-1]


def test_plan_cert_defaults_port_and_sni_to_host():
    stages = curl_pipeline.plan(_parse(["cert", "homepage.daniel-hunter.com"]))
    assert stages == curl_pipeline.cert_stages(
        "homepage.daniel-hunter.com", 443, "homepage.daniel-hunter.com"
    )


def test_plan_cert_explicit_port_and_sni():
    stages = curl_pipeline.plan(
        _parse(["cert", "10.0.0.161:443", "--sni", "homepage.daniel-hunter.com"])
    )
    assert stages == curl_pipeline.cert_stages(
        "10.0.0.161", 443, "homepage.daniel-hunter.com"
    )


def test_cert_stages_is_a_two_stage_pipeline():
    s1, s2 = curl_pipeline.cert_stages("h", 443, "h")
    assert s1[:2] == ["openssl", "s_client"]
    assert "h:443" in s1
    assert s2[:2] == ["openssl", "x509"]


def _fake_cluster_ip():
    return "10.43.0.99"


def test_plan_loki_query_observability_store_uses_cluster_ip_without_pin(
    fake_k8s_endpoint,
):
    stages = curl_pipeline.plan(
        _parse(
            ["loki-query", '{service_name="claude-code"}', "--loki", "observability"]
        ),
        fake_k8s_endpoint,
        _fake_cluster_ip,
    )
    assert stages == [
        observability.curl_argv(
            obs_api.loki_query_url(
                "http://10.43.0.99:3100", '{service_name="claude-code"}', 100
            )
        )
    ]


def test_plan_loki_labels_observability_store_uses_cluster_ip_without_pin(
    fake_k8s_endpoint,
):
    stages = curl_pipeline.plan(
        _parse(["loki-labels", "--loki", "observability"]),
        fake_k8s_endpoint,
        _fake_cluster_ip,
    )
    assert stages == [
        observability.curl_argv("http://10.43.0.99:3100/loki/api/v1/labels")
    ]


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


def test_observability_loki_ip_reads_the_role_default():
    ip = observability.observability_loki_ip()
    assert ip.startswith("10.43."), ip


_TORZNAB_JSON = (
    '{"values": [["1", "Torznab failed: http://prowlarr:9696/21/api?apikey='
    + "f" * 32
    + '&t=search"]]}'
)


def test_stream_pipeline_redacts_the_loki_query_body(capfd):
    rc = curl_pipeline.stream_pipeline(
        [["printf", "%s", _TORZNAB_JSON]],
        redact=curl_pipeline.output_redaction("loki-query"),
    )
    out = capfd.readouterr().out
    assert rc == 0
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
