"""A probe that cannot read its source exits TEMP_FAIL (75), never a verdict code.

Exit 1 means the probe looked and saw something bad. A curl that failed or a
Prometheus query that returned no series is not that: nothing was observed, so a caller has to be able to read "retry" off the exit code. Each test stubs only the
transport (`subprocess.run`, which also carries the SOPS domain read) and drives the real code above it.

Run: uv run pytest scripts/diagnostics/tests/probe_alerts/test_probe_unreadable_source.py
"""

import json
import subprocess
from pathlib import Path

import pytest


from diagnostics import probe
from diagnostics.probe_lib import core
from lib.exit_codes import TEMP_FAIL
from _probe_health_fixtures import current_checkout
from diagnostics.probe_lib import health
from lib import kubectl

CURL_ERROR = "curl: (6) Could not resolve host: prometheus.local.example.test"


def _exit_code(call):
    """The code `call` exits with, whether it returns it or raises SystemExit carrying it."""
    try:
        return call()
    except SystemExit as exc:
        return exc.code


def _failing_transport(stderr, returncode):
    """A `subprocess.run` whose curl fails; the SOPS domain read still answers."""

    def run(argv, *args, **kwargs):
        if argv[0] == "sops":
            return subprocess.CompletedProcess(argv, 0, "example.test\n", "")
        return subprocess.CompletedProcess(argv, returncode, "", stderr)

    return run


@pytest.mark.parametrize(
    "body",
    ["null", '{"status": "error", "errorType": "bad_data", "error": "parse error"}'],
    ids=["null", "error-envelope"],
)
@pytest.mark.parametrize(
    "argv",
    [["metric", "up"], ["loki-query", '{app="x"}'], ["targets"], ["targets", "--pi"]],
)
def test_a_body_that_is_no_success_envelope_exits_temp_fail(monkeypatch, argv, body):
    def run(cmd, *args, **kwargs):
        out = "example.test\n" if cmd[0] == "sops" else body
        return subprocess.CompletedProcess(cmd, 0, out, "")

    monkeypatch.setattr(subprocess, "run", run)
    assert _exit_code(lambda: probe.main(argv)) == TEMP_FAIL


def test_a_failed_config_get_exits_temp_fail_with_the_failure_on_stderr(
    monkeypatch, capsys
):
    monkeypatch.setattr(subprocess, "run", _failing_transport(CURL_ERROR, 6))
    rc = _exit_code(
        lambda: core.config_get(
            "https://ha.local.example.test/api/states", 'header = "X: y"'
        )
    )
    captured = capsys.readouterr()
    assert rc == TEMP_FAIL
    assert "Could not resolve host" in captured.err


# The k8s half of `health`: a kubectl read that failed is not a workload that is absent.
def _k8s_tools(stderr):
    """A `lib.kubectl.Tools` that serves the prod node list and fails every other read."""
    nodes = {
        "items": [{"metadata": {"name": n}} for n in ("daniel-box", "daniel-server")]
    }

    def run(argv, timeout):
        if argv[-4:] == ["get", "nodes", "-o", "json"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(nodes), "")
        return subprocess.CompletedProcess(argv, 1, "", stderr)

    return kubectl.Tools(
        run=run,
        find_tool=lambda name: "/usr/local/bin/kubectl",
        find_kubeconfig=lambda: Path("/tmp/kubeconfig"),
    )


def test_a_failed_kubectl_read_under_health_is_unreadable_not_missing(capsys):
    tools = _k8s_tools("Unable to connect to the server: dial tcp: i/o timeout")
    rc = _exit_code(
        lambda: health.run_health(
            "jellyfin", served="prod", tools=tools, stale_reason=current_checkout
        )
    )
    captured = capsys.readouterr()
    assert rc == TEMP_FAIL
    assert "MISSING" not in captured.out
    assert "Unable to connect to the server" in captured.err


def test_a_notfound_kubectl_read_under_health_is_still_missing(capsys):
    tools = _k8s_tools(
        'Error from server (NotFound): deployments.apps "jellyfin" not found'
    )
    rc = _exit_code(
        lambda: health.run_health(
            "jellyfin", served="prod", tools=tools, stale_reason=current_checkout
        )
    )
    assert rc == 1
    assert "MISSING" in capsys.readouterr().out
