"""probe.py's command surface: argv parsing, URL building, output formatting.

These cover the pieces a subcommand is assembled from — the URL builders in `core`, the
argparse surface each probe_lib module declares, and the formatters each `run_*` prints through.

`test_probe_curl_pipeline.py` covers the routing itself: which host `plan()` asks and which URL it
builds for each streaming subcommand.
"""

import subprocess

import pytest

from diagnostics.probe_lib import arr
from diagnostics.probe_lib import cluster_ip
from diagnostics.probe_lib import metrics
from diagnostics.probe_lib import core
from lib import obs_api
from lib.json_types import JsonObject


def test_loki_query_url_encodes_logql_and_limit():
    url = obs_api.loki_query_url("https://loki.example", '{job="x"}', 50)
    assert (
        url
        == "https://loki.example/loki/api/v1/query_range?query=%7Bjob%3D%22x%22%7D&limit=50"
    )


def test_parse_duration_seconds_rejects_junk_rather_than_defaulting():
    """A silently-ignored duration would query Loki's one-hour default and report an empty
    window as 'nothing ran', which is the failure this flag exists to prevent."""
    for bad in ("6", "h", "6y", "-2d", "", "6 h"):
        with pytest.raises(SystemExit):
            core.parse_duration_seconds(bad)


def test_format_metric_vector_prints_labels_and_value_per_series():
    data: JsonObject = {
        "data": {
            "resultType": "vector",
            "result": [
                {
                    "metric": {"__name__": "monitor_status", "monitor_name": "Pi"},
                    "value": [1720000000, "1"],
                },
                {
                    "metric": {"__name__": "monitor_status", "monitor_name": "Loki"},
                    "value": [1720000000, "0"],
                },
            ],
        }
    }
    out = metrics.format_metric(data)
    assert "monitor_name=Pi = 1" in out
    assert "monitor_name=Loki = 0" in out
    # __name__ is dropped — it's the metric name, redundant here.
    assert "__name__" not in out


def test_format_metric_matrix_uses_latest_point():
    data: JsonObject = {
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"mountpoint": "/"},
                    "values": [[1, "10"], [2, "12"], [3, "15"]],
                }
            ],
        }
    }
    assert metrics.format_metric(data) == "mountpoint=/ = 15"


def test_format_loki_prints_lines_oldest_first_across_streams():
    data: JsonObject = {
        "data": {
            "resultType": "streams",
            "result": [
                {
                    "stream": {"container": "traefik"},
                    "values": [["30", "newest"], ["10", "oldest"]],
                },
                {"stream": {"container": "traefik"}, "values": [["20", "middle"]]},
            ],
        }
    }
    # Sorted by nanosecond timestamp so the newest line sits nearest the prompt.
    assert metrics.format_loki(data) == "oldest\nmiddle\nnewest"


def test_format_loki_shows_the_time_and_labels_of_each_stepped_value():
    data: JsonObject = {
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"app": "a"},
                    "values": [[1797897600, "8179"], [1797984000, "9063"]],
                },
                {"metric": {}, "values": [[1797897600.5, "7"]]},
            ],
        }
    }
    assert metrics.format_loki(data).splitlines() == [
        "2026-12-22T00:00:00Z app=a = 8179",
        "2026-12-22T00:00:00Z 7",
        "2026-12-23T00:00:00Z app=a = 9063",
    ]


def test_format_loki_prints_one_value_as_one_number():
    data: JsonObject = {
        "data": {
            "resultType": "vector",
            "result": [{"metric": {}, "value": [1797984001.5, "4874"]}],
        }
    }
    assert metrics.format_loki(data) == "4874"


@pytest.mark.parametrize("result_type", ["matrix", "vector"])
def test_format_loki_empty_metric_query_is_no_data(result_type):
    data: JsonObject = {"data": {"resultType": result_type, "result": []}}
    assert metrics.format_loki(data) == "no data"


# A `docker exec <arr> curl -H "X-Api-Key: <hex>" …/api/… | python3` pipeline
# both prompts AND leaks the key into argv / shell history / the log.


def test_arr_request_never_puts_key_in_argv():
    # Regression guard mirroring the ha token: the key travels via stdin --config, never argv.
    argv = core.ha_curl_argv(arr.arr_url("h", "sonarr", "health"))
    assert "--config" in argv
    assert not any("Api-Key" in a or "SECRET" in a for a in argv)


def test_resolve_arr_ip_uses_kubectl_not_docker(monkeypatch):
    monkeypatch.setattr(core, "k8s_namespace", lambda: "homelab")

    class FakeResult:
        returncode = 0
        stdout = "10.43.114.186"
        stderr = ""

    calls = []

    def fake_run(cluster, *argv, **kwargs):
        calls.append(argv)
        return FakeResult()

    monkeypatch.setattr(cluster_ip, "kubectl", fake_run)
    assert arr.resolve_arr_ip("sonarr") == "10.43.114.186"
    assert calls == [tuple(cluster_ip.k8s_service_ip_args("sonarr", "homelab"))]


def test_resolve_arr_ip_raises_on_kubectl_failure(monkeypatch):
    monkeypatch.setattr(core, "k8s_namespace", lambda: "homelab")

    class FakeResult:
        returncode = 1
        stdout = ""
        stderr = 'services "sonarr" not found'

    monkeypatch.setattr(
        cluster_ip, "kubectl", lambda cluster, *argv, **kwargs: FakeResult()
    )
    with pytest.raises(SystemExit) as excinfo:
        arr.resolve_arr_ip("sonarr")
    assert "sonarr" in str(excinfo.value)


def test_resolve_arr_ip_raises_on_empty_cluster_ip(monkeypatch):
    monkeypatch.setattr(core, "k8s_namespace", lambda: "homelab")

    class FakeResult:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(
        cluster_ip, "kubectl", lambda cluster, *argv, **kwargs: FakeResult()
    )
    with pytest.raises(SystemExit) as excinfo:
        arr.resolve_arr_ip("sonarr")
    assert "ClusterIP" in str(excinfo.value)


# core.get_status: the (status, body) curl GET postflight judges its checks by


def stub_curl(monkeypatch, run):
    """Replace the subprocess `get_status()` shells out to."""
    monkeypatch.setattr(subprocess, "run", run)


def test_get_parses_status_and_body(monkeypatch):
    class Result:
        returncode = 0
        stdout = '{"a": 1}\n200'
        stderr = ""

    stub_curl(monkeypatch, lambda *a, **kw: Result())
    assert core.get_status("http://x") == (200, '{"a": 1}')


def test_get_reports_curl_failure_as_status_zero(monkeypatch):
    class Result:
        returncode = 7
        stdout = ""
        stderr = "connection refused"

    stub_curl(monkeypatch, lambda *a, **kw: Result())
    assert core.get_status("http://x") == (0, "connection refused")


def test_get_reports_a_curl_that_never_returns_as_status_zero(monkeypatch):
    """The subprocess timeout is what turns a hung curl into a status-0 reply."""

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    stub_curl(monkeypatch, hang)
    status, body = core.get_status("http://x", timeout=3)
    assert status == 0
    assert "8s" in body


def test_credentials_never_reach_argv(monkeypatch):
    """The auth header goes in on stdin — a secret in argv would land in `ps`."""
    seen = {}

    class Result:
        returncode = 0
        stdout = "\n200"
        stderr = ""

    def fake_run(argv, input=None, **kw):
        seen["argv"] = argv
        seen["input"] = input
        return Result()

    stub_curl(monkeypatch, fake_run)
    core.get_status("http://x", 'header = "X-Api-Key: hunter2"\n')
    assert "hunter2" not in " ".join(seen["argv"])
    assert "hunter2" in seen["input"]
