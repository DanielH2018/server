#!/usr/bin/env python3
"""The banner's scrape-target section.

These drive `hooklib.service_lines` through its `run` and `scaled_to_zero` seams rather than
patching a module attribute, so they need no live cluster or Prometheus.

Run: uv run pytest .claude/hooks
"""

import os
import subprocess
import sys
import types

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from hooklib import service_lines


def _result(stdout, returncode=0):
    return types.SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


def _raises(exc):
    def boom(*_a, **_k):
        raise exc

    return boom


_TARGETS_ONE_DOWN = (
    '{"data":{"activeTargets":['
    '{"health":"up","labels":{"job":"traefik","instance":"traefik:8080"}},'
    '{"health":"down","labels":{"job":"loki","instance":"loki:3100"},'
    '"lastError":"connection refused"}'
    "]}}"
)

_TARGETS_ONE_SCALED_TO_ZERO = (
    '{"data":{"activeTargets":['
    '{"health":"down","labels":{"job":"terraria-stats","instance":"terraria-stats:9420"},'
    '"lastError":"connection refused"},'
    '{"health":"down","labels":{"job":"loki","instance":"loki:3100"},'
    '"lastError":"connection refused"}'
    "]}}"
)


def _targets(payload, scaled_to_zero=lambda run, job, ns: False):
    return service_lines.target_problems(
        lambda *a, **k: _result(payload),
        "/repo",
        namespace="homelab",
        scaled_to_zero=scaled_to_zero,
    )


def test_target_problems_asks_for_the_raw_json():
    """Plain `probe.py targets` prints a formatted view, which json.loads cannot read."""
    argvs = []

    def run(argv, _timeout):
        argvs.append(argv)
        return _result(_TARGETS_ONE_DOWN)

    service_lines.target_problems(
        run, "/repo", namespace="homelab", scaled_to_zero=lambda *a: False
    )
    assert argvs[0][-2:] == ["targets", "--json"]


def test_target_problems_flags_down():
    bad = _targets(_TARGETS_ONE_DOWN)
    assert len(bad) == 1
    assert "loki" in bad[0] and "connection refused" in bad[0]


def test_target_problems_filters_scaled_to_zero_deployments():
    # Deliberately scaled-to-0 targets are not reported.
    bad = _targets(
        _TARGETS_ONE_SCALED_TO_ZERO,
        scaled_to_zero=lambda run, job, ns: job == "terraria-stats",
    )
    assert len(bad) == 1
    assert "loki" in bad[0]
    assert not any("terraria-stats" in line for line in bad)


def _answers(stdout, returncode=0):
    return lambda *a, **k: _result(stdout, returncode)


def test_is_scaled_to_zero_true_when_replicas_zero():
    assert (
        service_lines.is_scaled_to_zero(_answers("0"), "terraria-stats", "homelab")
        is True
    )


@pytest.mark.parametrize(
    ("run", "namespace"),
    [
        pytest.param(_answers("1"), "homelab", id="running"),
        pytest.param(_answers("", 1), "homelab", id="kubectl-failed"),
        pytest.param(
            _raises(subprocess.TimeoutExpired("kubectl", 5)), "homelab", id="timed-out"
        ),
        pytest.param(_raises(AssertionError), None, id="no-namespace-asks-nothing"),
    ],
)
def test_an_answer_that_is_no_confirmed_zero_keeps_the_target_visible(run, namespace):
    assert service_lines.is_scaled_to_zero(run, "sonarr", namespace) is False


def test_k8s_namespace_reads_the_k8s_vars_file(tmp_path):
    assert service_lines.k8s_namespace(str(tmp_path)) is None
    (tmp_path / "k8s").mkdir()
    (tmp_path / "k8s" / "vars.yml").write_text("other: x\nk8s_namespace: homelab\n")
    assert service_lines.k8s_namespace(str(tmp_path)) == "homelab"
