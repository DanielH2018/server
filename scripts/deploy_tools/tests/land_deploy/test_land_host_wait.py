"""H3.9a's host wait: `host_targets`, the Prometheus transport, the settle rule and the deadline.

`test_land_host_wait_wiring.py` covers the pipeline's calls. Every boundary is a field of
`HostReads`, so no test renders in a real snapshot or reaches a live Prometheus.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_wait.py
"""

import json
import urllib.error
import urllib.parse
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from _land_fakes import make_landing
from deploy_tools.land_lib import host_prometheus, host_shared, host_wait
from deploy_tools.land_lib.host_wait import HostReads, HostTarget
from deploy_tools.land_lib.outcome import Outcome
from lib.repo_paths import REPO

MERGE = "a" * 40
PARENT = "b" * 40
LINK = "root/usr/lib/systemd/system/timers.target.wants/homelab-updater.timer"


def _at(hour: int, minute: int) -> float:
    return datetime(2026, 10, 17, hour, minute, tzinfo=UTC).timestamp()


def _pi(armed: bool = True) -> HostTarget:
    return HostTarget("daniel-pi0", armed=armed)


def _git(
    returncodes: dict[str, int] | None = None, stdout: dict[str, str] | None = None
):
    """A `git` whose exit code and output are keyed by its subcommand."""
    returncodes = returncodes or {}
    stdout = {"rev-parse": PARENT, **(stdout or {})}

    def git(*args, cwd=None, check=True):
        return SimpleNamespace(
            returncode=returncodes.get(args[0], 0), stdout=stdout.get(args[0], "")
        )

    return git


def _snapshots(
    tmp_path: Path, hosts: dict[str, list[str]], failed: str = "", packages=()
):
    """Snapshot roots holding `hosts/<host>/package.yml` for each host listed per commit,
    and `hosts/packages/<pkg>/package.yml` for each shared package in `packages`.
    """
    roots = {}
    for sha, names in hosts.items():
        root = tmp_path / sha[:1]
        for name in [*names, *(f"packages/{p}" for p in packages)]:
            (root / "hosts" / name).mkdir(parents=True)
            (root / "hosts" / name / "package.yml").write_text("{}\n")
        roots[sha] = root

    @contextmanager
    def snapshot(primary, sha):
        yield None if sha == failed else roots[sha]

    return snapshot, roots


def _reads(snapshot, trees: Mapping[tuple[str, str], Any], **kw) -> HostReads:
    """Reads whose renders answer `trees[(commit letter, host or package)]`."""
    return HostReads(
        snapshot=snapshot,
        render=lambda root, host: trees[(root.name, host)],
        render_package=lambda root, package: trees[(root.name, package)],
        git=kw.pop("git", _git()),
        **kw,
    )


def _nfpm(*depends: str) -> dict:
    lines = "".join(f"- {d}\n" for d in depends)
    return {"nfpm.yaml": ("file", 0o644, f"name: x\ndepends:\n{lines}".encode())}


def test_a_host_whose_render_differs_is_a_target_and_one_that_matches_is_not(tmp_path):
    snapshot, _ = _snapshots(
        tmp_path,
        {MERGE: ["daniel-pi0", "daniel-box"], PARENT: ["daniel-pi0", "daniel-box"]},
    )
    same = {"nfpm.yaml": ("file", 0o644, b"x")}
    trees = {
        ("a", "daniel-pi0"): {"nfpm.yaml": ("file", 0o644, b"new")},
        ("b", "daniel-pi0"): {"nfpm.yaml": ("file", 0o644, b"old")},
        ("a", "daniel-box"): same,
        ("b", "daniel-box"): same,
    }
    targets = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert [t.host for t in targets] == ["daniel-pi0"]


@pytest.mark.parametrize("failed", [MERGE, PARENT])
def test_a_failed_snapshot_makes_every_host_at_the_merge_commit_a_target(
    tmp_path, failed
):
    snapshot, _ = _snapshots(tmp_path, {MERGE: [], PARENT: []}, failed=failed)
    git = _git(
        returncodes={"cat-file": 0},
        stdout={"ls-tree": "hosts/daniel-pi0\nhosts/bootstrap-host.sh\n"},
    )
    calls = []

    def recording_git(*args, cwd=None, check=True):
        calls.append(args)
        if args[0] == "cat-file" and "bootstrap-host.sh" in args[2]:
            return SimpleNamespace(returncode=128, stdout="")
        return git(*args, cwd=cwd, check=check)

    reads = _reads(snapshot, {}, git=recording_git)
    targets = host_wait.host_targets(Path("/p"), MERGE, reads)
    assert targets == [HostTarget("daniel-pi0")]
    assert ("ls-tree", "--name-only", MERGE, "hosts/") in calls


def test_a_failed_render_makes_every_host_a_target(tmp_path):
    snapshot, _ = _snapshots(tmp_path, {MERGE: ["daniel-pi0"], PARENT: ["daniel-pi0"]})
    git = _git(stdout={"ls-tree": "hosts/daniel-pi0\n"})
    trees = {("a", "daniel-pi0"): host_wait.RenderFailed(), ("b", "daniel-pi0"): {}}
    targets = host_wait.host_targets(
        Path("/p"), MERGE, _reads(snapshot, trees, git=git)
    )
    assert targets == [HostTarget("daniel-pi0")]


def test_a_host_independent_of_a_changed_shared_package_is_clean(tmp_path):
    snapshot, _ = _snapshots(
        tmp_path, {MERGE: ["daniel-box"], PARENT: ["daniel-box"]}, packages=["tools"]
    )
    box = _nfpm("python3 (>= 3.12)", "age")
    trees = {
        ("a", "daniel-box"): box,
        ("b", "daniel-box"): box,
        ("a", "tools"): {"x": ("file", 0o644, b"new")},
        ("b", "tools"): {"x": ("file", 0o644, b"old")},
    }
    assert host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees)) == []


def test_a_failed_shared_package_render_makes_every_host_a_target(tmp_path):
    snapshot, _ = _snapshots(
        tmp_path, {MERGE: ["daniel-pi0"], PARENT: ["daniel-pi0"]}, packages=["tools"]
    )
    git = _git(stdout={"ls-tree": "hosts/daniel-pi0\n"})
    trees = {("a", "tools"): host_wait.RenderFailed(), ("b", "tools"): {}}
    targets = host_wait.host_targets(
        Path("/p"), MERGE, _reads(snapshot, trees, git=git)
    )
    assert targets == [HostTarget("daniel-pi0")]


def test_the_real_pi_render_depends_on_the_real_shared_packages():
    tree = host_wait.render_host_tree(REPO, "daniel-pi0")
    assert not isinstance(tree, host_wait.RenderFailed)
    assert "homelab-tools" in host_shared.depends_of(tree)
    assert host_wait._packages_in(REPO) >= {"homelab-tools", "homelab-updater"}
    assert host_wait.render_package_tree(REPO, "homelab-tools")


def test_the_enable_link_is_read_from_the_first_parent_not_the_merge(tmp_path):
    snapshot, _ = _snapshots(tmp_path, {MERGE: ["daniel-pi0"], PARENT: ["daniel-pi0"]})
    bare = {"nfpm.yaml": ("file", 0o644, b"x")}
    link = bare | {LINK: ("link", 0, b"../homelab-updater.timer")}
    trees = {("a", "daniel-pi0"): link, ("b", "daniel-pi0"): bare}
    [target] = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert target.armed is False

    trees = {("a", "daniel-pi0"): bare, ("b", "daniel-pi0"): link}
    [target] = host_wait.host_targets(Path("/p"), MERGE, _reads(snapshot, trees))
    assert target.armed is True


def test_the_real_pi_render_arms_the_updater():
    # A real render through the CLI, from this checkout.
    tree = host_wait.render_host_tree(REPO, "daniel-pi0")
    assert not isinstance(tree, host_wait.RenderFailed)
    assert host_wait._links(tree, host_wait.UPDATER_TIMER)


def test_the_git_fallback_finds_the_pi_at_head():
    hosts = host_wait._every_host(REPO, "HEAD", host_wait.REAL_READS)
    assert HostTarget("daniel-pi0") in hosts


def _prom(
    series: dict[str, list[dict]] | None = None,
    loopback: Exception | None = None,
    cluster: Exception | None = None,
):
    """A `fetch` answering each metric's query from `series`, raising per address."""
    urls = []

    def fetch(url: str, timeout: float) -> bytes:
        urls.append(url)
        failure = loopback if "//127.0.0.1:" in url else cluster
        if failure is not None:
            raise failure
        promql = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        metric = promql.split("{")[0]
        result = (series or {}).get(metric, [])
        return json.dumps({"status": "success", "data": {"result": result}}).encode()

    return fetch, urls


REFUSED = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def test_the_clusterip_is_read_from_the_inventory():
    address = host_prometheus.prometheus_cluster_ip()
    assert address is not None and address.count(".") == 3


def test_a_refused_loopback_falls_back_to_the_clusterip():
    fetch, urls = _prom(loopback=REFUSED)
    reads = HostReads(fetch=fetch, cluster_ip=lambda: "10.43.0.9")
    assert host_prometheus.query("up", reads) == []
    assert [u.split("/api")[0] for u in urls] == [
        "http://127.0.0.1:9090",
        "http://10.43.0.9:9090",
    ]


def _series(
    sha: str = MERGE[:12],
    ok: str = "1",
    success: str = "1760700000",
    installed: str | None = None,
):
    """daniel-pi0's series; `installed` is the host package's, absent on an older updater."""
    labels = {"host": "daniel-pi0"}
    package = labels | {"package": "homelab-daniel-pi0", "sha": installed}
    return {
        host_wait.INSTALLED: [{"metric": package, "value": [0, "1"]}]
        if installed
        else [],
        host_wait.APPLIED: [{"metric": labels | {"sha": sha}, "value": [0, "1"]}],
        host_wait.RECONCILE_OK: [{"metric": labels, "value": [0, ok]}],
        host_wait.LAST_SUCCESS: [{"metric": labels, "value": [0, success]}],
    }


def _wait(target, fetch, clock):
    """Run the wait to its end; return the Outcome, or None when it returned, and the sleeps."""
    ln, _ = make_landing()
    sleeps = []
    times = iter(clock)
    reads = HostReads(
        fetch=fetch,
        git=_git(returncodes={"merge-base": 1}),
        clock=lambda: next(times),
        sleep=sleeps.append,
    )
    try:
        host_wait.wait_for_hosts(ln, [target], MERGE, reads=reads)
    except Outcome as outcome:
        return outcome, sleeps
    return None, sleeps


def test_a_host_settled_on_the_first_query_never_waits():
    fetch, _ = _prom(_series())
    outcome, sleeps = _wait(_pi(armed=False), fetch, [_at(12, 0)])
    assert outcome is None and sleeps == []


def test_a_host_held_with_the_merge_installed_ends_deploy_failed_at_once():
    fetch, _ = _prom(_series(sha="c" * 12, ok="0", installed=MERGE[:12]))
    outcome, sleeps = _wait(_pi(), fetch, [_at(12, 0)])
    assert outcome and outcome.verdict == "deploy-failed"
    assert sleeps == []


def test_a_host_held_on_an_older_version_waits_for_its_one_try_at_the_merge():
    held, _ = _prom(_series(sha="c" * 12, ok="0", installed="d" * 12))
    fresh, _ = _prom(_series(installed=MERGE[:12]))
    answers = iter([held] * 4 + [fresh] * 4)
    outcome, sleeps = _wait(
        _pi(), lambda url, timeout: next(answers)(url, timeout), [_at(12, 0)]
    )
    assert outcome is None and len(sleeps) == 1


def test_a_host_still_held_past_the_limit_ends_deploy_failed():
    held, _ = _prom(_series(sha="c" * 12, ok="0", installed="d" * 12))
    outcome, sleeps = _wait(_pi(), held, [_at(12, 0), _at(13, 0)])
    assert outcome and outcome.verdict == "deploy-failed"
    assert len(sleeps) == 1


def test_a_held_host_the_merge_reaches_through_a_shared_package_is_stuck():
    target = replace(_pi(), via=frozenset({"homelab-tools"}))
    fetch, _ = _prom(_series(sha="c" * 12, ok="0", installed="d" * 12))
    outcome, sleeps = _wait(target, fetch, [_at(12, 0)])
    assert outcome and outcome.verdict == "deploy-failed"
    assert sleeps == []


def test_a_first_parent_with_no_enable_link_ends_deferred_naming_the_start_command():
    fetch, _ = _prom(_series(sha="c" * 12))
    outcome, sleeps = _wait(_pi(armed=False), fetch, [_at(12, 0)])
    assert outcome and (outcome.verdict, outcome.rc) == ("deferred", 75)
    assert "no timer is armed" in outcome.detail
    assert "sudo systemctl start homelab-updater.service" in outcome.detail
    assert sleeps == []


def test_a_mid_day_merge_waits_until_the_host_applies_printing_its_wait_once(capsys):
    stale, _ = _prom(_series(sha="c" * 12))
    fresh, _ = _prom(_series())
    answers = iter([stale] * 12 + [fresh] * 4)
    outcome, sleeps = _wait(
        _pi(),
        lambda url, timeout: next(answers)(url, timeout),
        [_at(12, 0), _at(12, 1), _at(12, 2), _at(12, 3)],
    )
    assert outcome is None and sleeps == [host_wait.POLL_S] * 3
    assert capsys.readouterr().out.count("waiting for hosts to apply: daniel-pi0") == 1


def test_an_unreachable_prometheus_is_not_settled_and_keeps_waiting():
    down, _ = _prom(loopback=REFUSED, cluster=REFUSED)
    up, _ = _prom(_series())
    answers = iter([down, down] + [up] * 4)
    outcome, sleeps = _wait(
        _pi(),
        lambda url, timeout: next(answers)(url, timeout),
        [_at(12, 0), _at(12, 1)],
    )
    assert outcome is None and sleeps == [host_wait.POLL_S]


def test_a_landing_that_gives_up_while_prometheus_is_down_ends_deferred():
    down, _ = _prom(loopback=REFUSED, cluster=REFUSED)
    outcome, _ = _wait(_pi(), down, [_at(12, 0), _at(13, 0)])
    assert outcome and (outcome.verdict, outcome.rc) == ("deferred", 75)


def test_a_target_whose_render_failed_waits_21_minutes_from_the_first_query():
    fetch, _ = _prom(_series(sha="c" * 12))
    clock = [_at(12, 0), _at(12, 21), _at(12, 22)]
    outcome, sleeps = _wait(HostTarget("daniel-pi0"), fetch, clock)
    assert outcome and (outcome.verdict, outcome.rc) == ("deferred", 75)
    assert "by 2026-10-17 12:21 UTC" in outcome.detail
    assert len(sleeps) == 2
