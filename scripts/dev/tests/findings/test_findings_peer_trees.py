"""The other host's worktree list, and the claims it holds when this host has no worktree.

Both hosts' operator checkouts make unprefixed branches, so only the peer's list tells a claim
made there from one whose worktree is gone.

Run: uv run pytest scripts/dev/tests/findings/test_findings_peer_trees.py
"""

import dataclasses
import subprocess

from _findings_fakes import Fakes, build_tools, facts, make_issue

from dev.findings import main
from dev.findings_lib.issue_model import claim_comment
from dev.findings_lib.peer_trees import peer_worktree_list
from lib.worktrees import Worktree

MINE = "worktree-mine"
OTHER = "worktree-issue-1132"
MINE_TREE = Worktree(
    path="/w/mine", head="abc1234", branch=MINE, locked=True, lock_reason="held"
)
PEER_TREE = Worktree(f"/w/{OTHER}", "abc1234", OTHER, False, "")
PORCELAIN = (
    "worktree /home/ubuntu/server\nHEAD aaa\nbranch refs/heads/master\n\n"
    f"worktree /home/ubuntu/server/.claude/worktrees/issue-1132\nHEAD bbb\n"
    f"branch refs/heads/{OTHER}\n"
)


def _run(stdout="", returncode=0, raises=None):
    seen = []

    def run(host, command, timeout):
        seen.append((host, command))
        if raises:
            raise raises
        return subprocess.CompletedProcess([], returncode, stdout, "")

    return run, seen


def test_the_reader_lists_the_other_hosts_worktrees():
    run, seen = _run(PORCELAIN)
    trees = peer_worktree_list("/home/ubuntu/my server", run, local_host="daniel-box")
    assert trees is not None
    assert [t.branch for t in trees] == ["master", OTHER]
    assert seen == [
        ("daniel-server", "git -C '/home/ubuntu/my server' worktree list --porcelain")
    ]


def test_a_failed_or_empty_peer_read_is_none_not_an_empty_list():
    for run, _ in (
        _run(returncode=255),
        _run(""),
        _run(raises=subprocess.TimeoutExpired("ssh", 15)),
    ):
        assert peer_worktree_list("/c", run, local_host="daniel-server") is None


def _tools(trees, *held: tuple[int, str]):
    """Tools and calls for one issue per (number, holder), whose peer host registers ``trees``."""
    issues = [make_issue(n, comments=[claim_comment(wt, None, "t")]) for n, wt in held]
    view = {i["number"]: i for i in issues}
    tools, calls = build_tools(
        Fakes(issues=issues, view=view, worktree_facts=facts([MINE_TREE]))
    )
    return dataclasses.replace(tools, peer_worktrees=lambda *_args: trees), calls


def test_reap_holds_a_claim_with_no_local_worktree_when_the_peer_cannot_be_read(capsys):
    tools, calls = _tools(None, (1132, OTHER))
    assert main(["reap"], tools) == 0
    assert calls.gh == []
    out = capsys.readouterr().out
    assert "reap: 0 stale claim(s) released" in out
    # Stdout, because the weekly sweep relays only reap's stdout on exit 0.
    assert "could not be read; held 1 claim(s) with no worktree here: #1132" in out


def test_reap_holds_a_claim_whose_worktree_the_peer_host_registers(capsys):
    tools, calls = _tools([PEER_TREE], (1132, OTHER), (6841, "worktree-gone"))
    assert main(["reap"], tools) == 0
    assert [c[:3] for c in calls.gh] == [["issue", "comment", "6841"]]
    out = capsys.readouterr().out
    assert "reap: 1 stale claim(s) released" in out
    assert "could not be read" not in out


def test_claim_does_not_reap_a_claim_the_peer_registers(capsys):
    tools, calls = _tools([PEER_TREE], (1132, OTHER))
    assert main(["claim", "1132", "--worktree", MINE], tools) == 3
    assert f"already claimed by `{OTHER}`" in capsys.readouterr().err
    assert calls.gh == []
