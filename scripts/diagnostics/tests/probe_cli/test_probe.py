"""`probe.py`'s building blocks: durations, formatted output, a Service's ClusterIP, the curl GET.

`test_probe_curl_pipeline.py` covers which host and URL each streaming subcommand asks, and
`test_probe_main.py` the exit code and verdict line.
"""

import subprocess

import pytest

from diagnostics.probe_lib import cluster_ip
from diagnostics.probe_lib import metrics
from diagnostics.probe_lib import core
from lib import observability
from lib.json_types import JsonObject, JsonValue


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


def test_format_metric_prints_every_point_of_a_range_with_its_time():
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
    assert metrics.format_metric(data).splitlines() == [
        "1970-01-01T00:00:01Z mountpoint=/ = 10",
        "1970-01-01T00:00:02Z mountpoint=/ = 12",
        "1970-01-01T00:00:03Z mountpoint=/ = 15",
    ]


def test_format_metric_says_how_many_points_of_a_long_range_it_left_out():
    values: list[JsonValue] = [[ts, str(ts)] for ts in range(1, 251)]
    data: JsonObject = {
        "data": {"resultType": "matrix", "result": [{"metric": {}, "values": values}]}
    }
    first, *shown = metrics.format_metric(data).splitlines()
    assert first.startswith("(50 earlier values not shown")
    assert (shown[0], shown[-1]) == (
        "1970-01-01T00:00:51Z 51",
        "1970-01-01T00:04:10Z 250",
    )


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
    assert [line.split()[-1] for line in metrics.format_loki(data).splitlines()] == [
        "oldest",
        "middle",
        "newest",
    ]


def _streams(*streams: tuple[dict[str, str], str]) -> JsonObject:
    """A log answer holding one line per (labels, line), a second apart from 2026-12-22."""
    return {
        "data": {
            "resultType": "streams",
            "result": [
                {"stream": {**labels}, "values": [[f"{1797897600 + n}000000000", line]]}
                for n, (labels, line) in enumerate(streams)
            ],
        }
    }


def test_format_loki_names_the_app_only_when_several_answer():
    sonarr = {"container": "sonarr", "machine": "daniel-box"}
    assert (
        metrics.format_loki(_streams((sonarr, "one"), (sonarr, "two")))
        == "2026-12-22T00:00:00Z one\n2026-12-22T00:00:01Z two"
    )
    sshd = {"job": "authlog", "program": "sshd"}
    assert (
        metrics.format_loki(_streams((sonarr, "one"), (sshd, "two")))
        == "2026-12-22T00:00:00Z [sonarr@daniel-box] one\n2026-12-22T00:00:01Z [sshd] two"
    )


@pytest.mark.parametrize(
    "line", ['{"level":"info"}', "2026-12-22T01:02:03.4+00:00 daniel-box sshd: hi"]
)
def test_format_loki_leaves_a_json_or_dated_line_as_it_is(line):
    assert metrics.format_loki(_streams(({"container": "a"}, line))) == line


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


def _completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def test_resolve_service_ip_uses_kubectl_not_docker(monkeypatch):
    monkeypatch.setattr(core, "k8s_namespace", lambda: "homelab")
    calls = []

    def fake_run(cluster, *argv, **kwargs):
        calls.append(argv)
        return _completed("10.43.114.186")

    monkeypatch.setattr(cluster_ip, "kubectl", fake_run)
    assert cluster_ip.resolve_service_ip("sonarr") == "10.43.114.186"
    assert calls == [tuple(cluster_ip.k8s_service_ip_args("sonarr", "homelab"))]


@pytest.mark.parametrize(
    ("answer", "raised", "message"),
    [
        (
            _completed(returncode=1, stderr='services "sonarr" not found'),
            observability.Unreadable,
            'services "sonarr" not found',
        ),
        (_completed(), SystemExit, "sonarr has no ClusterIP"),
    ],
    ids=["a-failed-read-is-unreadable", "a-service-with-no-ip-is-a-failure"],
)
def test_resolve_service_ip_refuses_an_answer_with_no_ip(
    monkeypatch, answer, raised, message
):
    monkeypatch.setattr(core, "k8s_namespace", lambda: "homelab")
    monkeypatch.setattr(cluster_ip, "kubectl", lambda cluster, *argv, **kw: answer)
    with pytest.raises(SystemExit) as excinfo:
        cluster_ip.resolve_service_ip("sonarr")
    assert excinfo.type is raised
    assert message in str(excinfo.value)


# core.get_status: the (status, body) curl GET postflight judges its checks by


def test_get_parses_status_and_body(monkeypatch):
    answer = _completed('{"a": 1}\n200')
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: answer)
    assert core.get_status("http://x") == (200, '{"a": 1}')


def test_get_reports_curl_failure_as_status_zero(monkeypatch):
    answer = _completed(returncode=7, stderr="connection refused")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: answer)
    assert core.get_status("http://x") == (0, "connection refused")


def test_get_reports_a_curl_that_never_returns_as_status_zero(monkeypatch):
    """The subprocess timeout is what turns a hung curl into a status-0 reply."""

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", hang)
    status, body = core.get_status("http://x", timeout=3)
    assert status == 0
    assert "8s" in body


@pytest.mark.parametrize("get", [core.get_status, core.config_get])
def test_credentials_never_reach_argv(monkeypatch, get):
    """The auth header goes in on stdin, because a secret in argv lands in `ps`."""
    seen = {}

    def fake_run(argv, input=None, **kw):
        seen.update(argv=argv, input=input)
        return _completed("\n200")

    monkeypatch.setattr(subprocess, "run", fake_run)
    get("http://x", 'header = "X-Api-Key: hunter2"\n')
    assert "hunter2" not in " ".join(seen["argv"])
    assert "hunter2" in seen["input"]
