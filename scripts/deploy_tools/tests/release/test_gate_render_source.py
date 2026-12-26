#!/usr/bin/env python3
"""Which checkout the health gate renders the deployed role's manifests from.

`probe.py health <tag>` enumerates the workloads it must gate by rendering the role's
manifests, from the checkout the probe.py it ran came from. A landing that deployed a
snapshot of its merge commit has not moved the primary checkout at
all, so gating from there enumerates nothing for a role that commit ADDS and the whole gate
reads `skipped` -- green, on the first landing of a new service.

Its own module rather than beside the health gate's other tests, because it asks a question
of its own.

Run: uv run pytest scripts/deploy_tools/tests/release/test_gate_render_source.py
"""

import subprocess
from pathlib import Path

from deploy_tools.land_lib import health_gate as notify_mod
from lib import snapshot_uv


def _result(returncode, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def test_the_gate_renders_from_the_checkout_it_is_pointed_at(tmp_path):
    """A landing gates the snapshot it deployed, not the checkout land.py lives in.

    The argv assertions are the load-bearing ones: `probe.py` is named RELATIVELY, which is
    the mechanism by which `cwd` moves the render root, and every absolute path the argv
    carries (`lib.snapshot_uv`'s project and import root) is inside that same tree. A path
    into another checkout would make `cwd` decorative and the gate would still report `ok`
    from the wrong tree.
    """
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs.get("cwd")))
        return _result(0, "sonarr: 1/1 ready, 1 updated, restarts=0")

    ok, _lines, *_ = notify_mod.gate(
        ["sonarr"], tools=notify_mod.GateTools(run=run), cwd=tmp_path
    )
    argv, cwd = seen[0]
    assert ok is True
    assert cwd == tmp_path
    assert argv == snapshot_uv.argv(
        tmp_path, "python", "scripts/diagnostics/probe.py", "health", "sonarr"
    )
    absolute = [a.split("=")[-1] for a in map(str, argv) if a.split("=")[-1][:1] == "/"]
    assert all(Path(a).is_relative_to(tmp_path) for a in absolute), absolute


def test_without_a_cwd_the_gate_renders_this_checkout(tmp_path):
    """CLEAN half: a caller that names no checkout gets the one this file lives in."""
    seen = []

    def run(argv, **kwargs):
        seen.append(kwargs.get("cwd"))
        return _result(0, "sonarr: 1/1 ready, 1 updated, restarts=0")

    notify_mod.gate(["sonarr"], tools=notify_mod.GateTools(run=run))
    assert seen == [notify_mod.REPO]


def test_a_tag_with_no_workload_is_skipped(tmp_path):
    def run(argv, **kwargs):
        return _result(notify_mod.PROBE_NOT_APPLICABLE, "config: no workload")

    state, _detail, _inputs = notify_mod.check_one(
        "config", tools=notify_mod.GateTools(run=run), cwd=tmp_path
    )
    assert state == "skipped"
