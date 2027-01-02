"""Which request `metric`, `targets`, `loki-query`, `loki-labels` and `cert` make, and what prints.

`--dry-run` prints the request without making it, so these are the tests that catch a subcommand
pointed at the wrong host or built with the wrong query — the class of bug that returns a
confident answer about the wrong thing.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_requests.py
"""

import json
import subprocess

import pytest

from diagnostics import probe
from lib import estate
from lib import observability
from lib.exit_codes import PROBE_UNREADABLE, USAGE_ERROR


def _pin(name):
    host = f"{name}.local.{estate.domain()}"
    return f"{host}:443:{estate.metallb_vip()}"


def _dry_run(capsys, *argv):
    """The argv lines `probe.py --dry-run <argv>` prints, split into words."""
    assert probe.main(["--dry-run", *argv]) == 0
    return [line.split() for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize(
    ("argv", "path", "route", "wait"),
    [
        pytest.param(
            ["metric", "up==0"],
            "/api/v1/query?query=up%3D%3D0",
            "prometheus",
            10,
            id="metric-encodes-its-promql",
        ),
        pytest.param(
            ["targets"],
            "/api/v1/targets",
            "prometheus",
            10,
            id="targets-asks-prometheus",
        ),
        pytest.param(
            ["loki-labels"],
            "/loki/api/v1/labels",
            "loki-homelab",
            10,
            id="loki-labels-asks-homelab-by-default",
        ),
        pytest.param(
            ["loki-query", '{job="x"}', "--limit", "50"],
            "/loki/api/v1/query_range?query=%7Bjob%3D%22x%22%7D&limit=50",
            "loki-homelab",
            60,
            id="loki-query-encodes-its-logql-and-sends-its-limit",
        ),
    ],
)
def test_a_subcommand_asks_the_right_route_for_the_right_url(
    capsys, monkeypatch, argv, path, route, wait
):
    monkeypatch.delenv(observability.VIA_PROXY_ENV, raising=False)
    url = f"https://{route}.local.{estate.domain()}{path}"
    expected = observability.curl_argv(url, timeout=wait, resolve=_pin(route))
    assert _dry_run(capsys, *argv) == [expected]


@pytest.mark.parametrize("argv", [["loki-query", '{job="x"}'], ["loki-labels"]])
def test_the_observability_store_is_asked_by_its_cluster_ip(capsys, argv):
    ((*_, url),) = _dry_run(capsys, *argv, "--loki", "observability")
    assert url.startswith(
        f"http://{observability.observability_loki_ip()}:3100/loki/api/v1/"
    )


def test_a_bare_claude_code_selector_is_routed_to_observability(capsys):
    argv = ["loki-query", '{service_name="claude-code"}']
    assert probe.main(["--dry-run", *argv]) == 0
    out, err = capsys.readouterr()
    assert f"http://{observability.observability_loki_ip()}:3100/" in out
    assert "observability" in err


@pytest.mark.parametrize(
    ("argv", "connect", "servername"),
    [
        (["home.example"], "home.example:443", "home.example"),
        (
            ["10.0.0.161:8443", "--sni", "home.example"],
            "10.0.0.161:8443",
            "home.example",
        ),
    ],
    ids=["port-and-sni-default-to-the-host", "an-explicit-port-and-sni-are-used"],
)
def test_cert_decodes_the_cert_the_target_serves_for_the_sni(
    capsys, argv, connect, servername
):
    s_client, x509 = _dry_run(capsys, "cert", *argv)
    assert s_client[:2] == ["openssl", "s_client"]
    assert s_client[s_client.index("-connect") + 1] == connect
    assert s_client[s_client.index("-servername") + 1] == servername
    assert x509[:2] == ["openssl", "x509"]


def test_cert_names_the_connection_error_when_no_certificate_came_back(
    monkeypatch, capsys
):
    def run(argv, **kwargs):
        if argv[1] == "s_client":
            assert kwargs["timeout"] <= 10
            return subprocess.CompletedProcess(argv, 1, "", "connect:errno=111")
        return subprocess.CompletedProcess(argv, 1, "", "unable to load certificate")

    monkeypatch.setattr(subprocess, "run", run)
    assert probe.main(["cert", "home.example"]) == PROBE_UNREADABLE
    assert "connect:errno=111" in capsys.readouterr().err


def _curl_answers(monkeypatch, body):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_: subprocess.CompletedProcess(argv, 0, body, ""),
    )


def test_loki_query_json_prints_a_redacted_body(monkeypatch, capsys):
    line = f"Torznab failed: http://prowlarr:9696/21/api?apikey={'f' * 32}&t=search"
    _curl_answers(
        monkeypatch,
        json.dumps(
            {"status": "success", "data": {"result": [{"values": [["1", line]]}]}}
        ),
    )
    assert probe.main(["loki-query", '{app="sonarr"}', "--json"]) == 0
    out = capsys.readouterr().out
    assert "f" * 32 not in out
    ((_, printed),) = json.loads(out)["data"]["result"][0]["values"]
    assert "apikey=<redacted>&t=search" in printed


@pytest.mark.parametrize("name", ["metric", "prom", "promql", "prom-query"])
def test_every_name_of_a_subcommand_runs_it(capsys, name):
    assert _dry_run(capsys, name, "up") == _dry_run(capsys, "metric", "up")


def test_dry_run_is_accepted_on_either_side_of_the_subcommand(monkeypatch, capsys):
    def no_read(argv, **_):
        raise AssertionError(f"a dry run read something: {argv}")

    monkeypatch.setattr(subprocess, "run", no_read)
    before = _dry_run(capsys, "flux")
    assert probe.main(["flux", "--dry-run"]) == 0
    assert [line.split() for line in capsys.readouterr().out.splitlines()] == before


def test_dry_run_is_refused_by_a_subcommand_that_cannot_print_its_reads(capsys):
    with pytest.raises(SystemExit) as exc:
        probe.main(["--dry-run", "landing"])
    assert exc.value.code == USAGE_ERROR
    assert "landing has no --dry-run" in capsys.readouterr().err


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
