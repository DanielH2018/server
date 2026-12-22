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
from lib.inventory_lists import host_vars_file


def _result(returncode, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def _k8s_tools(run):
    return notify_mod.GateTools(run=run, tag_platforms=lambda tag, **_: {"k8s"})


def _k8s_inventory(root, tag):
    """Write a checkout whose ONLY service list entry is `tag`."""
    (root / "hosts").mkdir(parents=True)
    (root / "k8s").mkdir()
    (root / "k8s" / "services.yml").write_text(f"containers_list:\n  - name: {tag}\n")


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

    ok, _lines, *_ = notify_mod.gate(["sonarr"], tools=_k8s_tools(run), cwd=tmp_path)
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

    notify_mod.gate(["sonarr"], tools=_k8s_tools(run))
    assert seen == [notify_mod.REPO]


def test_the_platform_routing_reads_the_tree_the_probe_renders(tmp_path):
    """A tag declared only at the deployed commit routes to k8s alone, not k8s-first.

    The manifests came from the snapshot while `tag_platforms` read the calling checkout's
    service list, so the two halves of one verdict came from two trees. For a PR that adds a
    role and its `k8s/services.yml` entry together, the calling tree answers `set()`, which
    falls to the last branch of `check_one` and probes the Pi after a cluster miss.

    Driven through the real `tag_platforms`: a stub would assert nothing about which service
    list was read. A not-applicable cluster probe reads `skipped` only when it is the sole
    probe.
    """
    tag = "added-at-the-snapshot"
    _k8s_inventory(tmp_path, tag)
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return _result(notify_mod.PROBE_NOT_APPLICABLE, f"{tag}: no workload")

    state, _detail, _inputs = notify_mod.check_one(
        tag, tools=notify_mod.GateTools(run=run), cwd=tmp_path
    )
    assert state == "skipped"
    assert [("--docker" in argv) for argv in seen] == [False]


def test_a_pi_compose_service_tag_probes_the_pi_alone(tmp_path):
    """#929: `alloy` is a Pi compose service and a cluster DaemonSet's name.

    Read from the Pi's `compose_services`, the tag routes to `--docker` alone, so the
    DaemonSet's ready pods cannot answer for the Pi's container.
    """
    _k8s_inventory(tmp_path, "loki-homelab")
    pi_vars = host_vars_file("daniel-pi", tmp_path / "hosts")
    pi_vars.parent.mkdir()
    pi_vars.write_text("compose_services:\n  - name: alloy\n")
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return _result(0, "alloy: running")

    state, _detail, _inputs = notify_mod.check_one(
        "alloy", tools=notify_mod.GateTools(run=run), cwd=tmp_path
    )
    assert state == "ok"
    assert [("--docker" in argv) for argv in seen] == [True]


def test_a_tag_no_tree_declares_still_probes_k8s_first(tmp_path):
    """CLEAN half: the fallback order is unchanged for a tag the rendered tree does not declare.

    Same call with an inventory that declares nothing -- `set()` keeps the old order, k8s then
    `--docker`, which is what a block tag reaching the gate relies on.
    """
    (tmp_path / "hosts").mkdir(parents=True)
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return _result(0, "config: up")

    notify_mod.check_one("config", tools=notify_mod.GateTools(run=run), cwd=tmp_path)
    assert [("--docker" in argv) for argv in seen] == [False]
