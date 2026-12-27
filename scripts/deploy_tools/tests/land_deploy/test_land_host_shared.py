"""`host_targets` waits on a host for a shared package only when the deb the host installs differs.

A host the merge reaches only that way settles on the shared package's installed SHA.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_shared.py
"""

from pathlib import Path

import pytest

from _land_fakes import make_landing
from deploy_tools.land_lib import host_wait
from deploy_tools.land_lib.host_wait import HostReads, HostTarget
from deploy_tools.land_lib.outcome import Outcome
from lib.systemd_timer import timer_settings
from test_land_host_wait import (
    MERGE,
    PARENT,
    QUARTER_HOUR_DROPIN,
    SHARED_TIMER,
    _at,
    _git,
    _nfpm,
    _prom,
    _reads,
    _snapshots,
)


def _tools(amd64: bytes, arm64: bytes) -> dict:
    """A shared package with tools: one deb directory per architecture."""
    return {
        f"{arch}/{name}": ("file", 0o644, body)
        for arch, pin in (("amd64", amd64), ("arm64", arm64))
        for name, body in (
            ("nfpm.yaml", f"arch: {arch}\n".encode()),
            ("tools.json", pin),
        )
    }


def test_an_arch_all_shared_package_change_targets_every_dependent_host(tmp_path):
    hosts = ["daniel-box", "daniel-pi0"]
    snapshot, _ = _snapshots(
        tmp_path, {MERGE: hosts, PARENT: hosts}, packages=["updater"]
    )
    nfpm = ("nfpm.yaml", ("file", 0o644, b"arch: all\n"))
    trees = {
        **{(c, h): _nfpm("updater") for c in "ab" for h in hosts},
        ("a", "updater"): dict([nfpm, ("x", ("file", 0o644, b"new"))]),
        ("b", "updater"): dict([nfpm, ("x", ("file", 0o644, b"old"))]),
    }
    targets = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert [t.host for t in targets] == hosts


def test_a_host_reached_only_through_a_shared_package_waits_on_that_package(tmp_path):
    hosts = ["daniel-box", "daniel-pi0"]
    snapshot, _ = _snapshots(
        tmp_path, {MERGE: hosts, PARENT: hosts}, packages=["tools"]
    )
    trees = {
        **{(c, h): _nfpm("tools") for c in "ab" for h in hosts},
        ("a", "daniel-pi0"): {**_nfpm("tools"), "x": ("file", 0o644, b"new")},
        ("a", "tools"): _tools(b"a2", b"p2"),
        ("b", "tools"): _tools(b"a", b"p"),
    }
    targets = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert {t.host: t.via for t in targets} == {
        "daniel-box": {"tools"},
        "daniel-pi0": frozenset(),
    }


def _box(via: frozenset[str]) -> HostTarget:
    triggers, delay = timer_settings(SHARED_TIMER, [QUARTER_HOUR_DROPIN])
    return HostTarget("daniel-box", armed=True, triggers=triggers, delay=delay, via=via)


def _box_series(installed: str) -> dict:
    """daniel-box's host package applied at an ancestor, and homelab-tools at `installed`."""
    box = {"host": "daniel-box"}
    tools = box | {"package": "homelab-tools", "sha": installed}
    return {
        host_wait.APPLIED: [{"metric": box | {"sha": "c" * 12}, "value": [0, "1"]}],
        host_wait.INSTALLED: [{"metric": tools, "value": [0, "1"]}],
        host_wait.RECONCILE_OK: [{"metric": box, "value": [0, "1"]}],
    }


@pytest.mark.parametrize(
    ("installed", "verdict"), [(MERGE[:12], None), ("c" * 12, "deferred")]
)
def test_a_shared_package_target_settles_on_the_installed_shared_package(
    installed, verdict
):
    ln, _ = make_landing()
    times = iter([_at(12, 0), _at(12, 30), _at(13, 0)])
    reads = HostReads(
        fetch=_prom(_box_series(installed))[0],
        git=_git(returncodes={"merge-base": 1}),
        clock=lambda: next(times),
        sleep=lambda s: None,
    )
    try:
        host_wait.wait_for_hosts(ln, [_box(frozenset({"homelab-tools"}))], MERGE, reads)
        ended = None
    except Outcome as outcome:
        ended = outcome.verdict
    assert ended == verdict
