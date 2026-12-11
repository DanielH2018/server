"""`host_targets` waits on a host for a shared package only when the deb the host installs differs.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_shared.py
"""

from pathlib import Path

import pytest

from deploy_tools.land_lib import host_wait
from deploy_tools.land_lib.host_shared import HOST_ARCHES
from lib.repo_paths import REPO
from test_land_host_wait import MERGE, PARENT, _nfpm, _reads, _snapshots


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


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (_tools(b"a", b"p"), _tools(b"a2", b"p"), ["daniel-box"]),
        (_tools(b"a", b"p"), _tools(b"a", b"p2"), ["daniel-pi"]),
        (_tools(b"a", b"p"), _tools(b"a2", b"p2"), ["daniel-box", "daniel-pi"]),
    ],
    ids=["amd64-only", "arm64-only", "both"],
)
def test_a_shared_package_change_targets_only_the_hosts_of_the_changed_arch(
    tmp_path, old, new, expected
):
    hosts = ["daniel-box", "daniel-pi"]
    snapshot, _ = _snapshots(
        tmp_path, {MERGE: hosts, PARENT: hosts}, packages=["tools"]
    )
    tree = _nfpm("tools")
    trees = {
        **{(c, h): tree for c in "ab" for h in hosts},
        ("a", "tools"): new,
        ("b", "tools"): old,
    }
    targets = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert [t.host for t in targets] == expected


def test_an_arch_all_shared_package_change_targets_every_dependent_host(tmp_path):
    hosts = ["daniel-box", "daniel-pi"]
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


def arch_problems(hosts: set[str]) -> list[str]:
    """Each host with a package that `HOST_ARCHES` does not name, and each name with no package."""
    return [
        *(
            f"{h} has a package and no HOST_ARCHES entry"
            for h in sorted(hosts - set(HOST_ARCHES))
        ),
        *(
            f"{h} is in HOST_ARCHES and has no package"
            for h in sorted(set(HOST_ARCHES) - hosts)
        ),
    ]


def test_host_arches_names_every_host_with_a_package_is_clean():
    hosts = host_wait._hosts_in(REPO)
    assert "daniel-pi" in hosts
    assert arch_problems(hosts) == []


def test_a_host_missing_from_host_arches_is_flagged():
    hosts = {*HOST_ARCHES, "daniel-new"}
    assert arch_problems(hosts) == ["daniel-new has a package and no HOST_ARCHES entry"]
