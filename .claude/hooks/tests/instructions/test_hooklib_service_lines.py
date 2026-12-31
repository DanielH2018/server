#!/usr/bin/env python3
"""The banner's scrape-target section.

These drive `hooklib.service_lines` through its `run` seam rather than
patching a module attribute, so they need no live cluster or Prometheus.

Run: uv run pytest .claude/hooks
"""

import os
import sys
import types


sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from hooklib import service_lines


def _result(stdout, returncode=0):
    return types.SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


_TARGETS_ONE_DOWN = (
    '{"data":{"activeTargets":['
    '{"health":"up","labels":{"job":"traefik","instance":"traefik:8080"}},'
    '{"health":"down","labels":{"job":"loki","instance":"loki:3100"},'
    '"lastError":"connection refused"}'
    "]}}"
)


def _targets(payload):
    return service_lines.target_problems(lambda *a, **k: _result(payload))


def test_target_problems_asks_for_the_raw_json():
    """Plain `probe.py targets` prints a formatted view, which json.loads cannot read."""
    argvs = []

    def run(argv, _timeout):
        argvs.append(argv)
        return _result(_TARGETS_ONE_DOWN)

    service_lines.target_problems(run)
    assert argvs[0][-2:] == ["targets", "--json"]


def test_target_problems_flags_down():
    bad = _targets(_TARGETS_ONE_DOWN)
    assert len(bad) == 1
    assert "loki" in bad[0] and "connection refused" in bad[0]
