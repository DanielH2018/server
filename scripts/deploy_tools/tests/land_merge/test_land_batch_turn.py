"""How a landing batch treats the landing turn when GitHub refuses a read for its rate.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_batch_turn.py

A rate-limit wait gives the turn back for its length (`Landing.without_turn`). A member's wait
ends the batch, and so does a holder's own wait after which it could not take the turn back.
`test_land_batch.py` has how a batch forms, and the same fixture and model.
"""

import subprocess
from dataclasses import replace

import pytest

from _land_batch_fakes import GREEN, OWN, answers, head_of, land
from _land_fakes import Fakes
from deploy_tools import await_ci
from lib.exit_codes import CI_PENDING

LIMITED = subprocess.CalledProcessError(
    1, "gh", stderr="gh: You have exceeded a secondary rate limit. (HTTP 403)"
)


def _reads_master(args) -> bool:
    """The batch reads master's tip before it stacks on it."""
    return "repos/{owner}/{repo}/git/ref/heads/master" in args


def _reads_7s_files(args) -> bool:
    """The holder reads PR 7's files while it checks 7 for the batch."""
    return args[:3] == ("pr", "view", "7") and "files,headRefOid" in args


def _refuse_once(ln, hub, read, meanwhile=lambda: None) -> list:
    """Have GitHub refuse the first call `read` matches, running `meanwhile` as it does."""
    refused = []

    def gh_json(*args, **kwargs):
        if read(args) and not refused:
            refused.append(args)
            meanwhile()
            raise LIMITED
        return hub.gh_json(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
    return refused


def test_a_holder_stacks_its_batch_only_once_it_holds_the_turn_again(batch_of):
    ln, hub, _ = batch_of(drafts=("7",))
    _refuse_once(ln, hub, _reads_master)
    refusing = ln.tools.gh_json

    def gh_json(*args, **kwargs):
        if args[2:4] == ("POST", "repos/{owner}/{repo}/git/refs"):
            hub.calls.append(("stack", (), {}))
        return refusing(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
    land(ln)
    order = [
        c[0]
        for c in hub.calls
        if c[0] in ("try_turn", "release_turn", "sleep", "stack")
    ]
    assert order[:5] == ["try_turn", "release_turn", "sleep", "try_turn", "stack"]
    assert hub.merged == [OWN, "7"]


def test_a_holder_that_loses_the_turn_after_its_batchs_run_merges_its_own_pr(batch_of):
    ln, hub, _ = batch_of(
        drafts=("7",),
        fakes=Fakes(turn=[True, False]),
        run=((CI_PENDING, "the batch's run is going"), GREEN),
    )
    ci, reads = ln.tools.await_ci, []

    def read_ci(sha, timeout, on_checks):
        if sha == head_of(OWN):
            reads.append(sha)
            if len(reads) == 1:
                raise await_ci.RateLimitedError(30)
            if len(reads) > 10:
                pytest.fail("the landing polls its green head and never merges it")
        return ci(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=read_ci)
    land(ln)
    assert ln.batched_s > 0, "the batch's run took time for the wait to miscount"
    assert hub.merged == [OWN]


def test_a_members_rate_limit_wait_gives_the_turn_back_and_forms_no_batch(batch_of):
    ln, hub, the_line = batch_of(drafts=("7",))
    _refuse_once(ln, hub, _reads_7s_files)
    land(ln)
    order = [c[0] for c in hub.calls if c[0] in ("try_turn", "release_turn", "sleep")]
    assert order[:3] == ["try_turn", "release_turn", "sleep"]
    assert hub.stacked == {} and hub.batch_prs == []
    assert hub.merged == [OWN]
    assert answers(the_line, "7") == [""]


def test_a_draft_the_next_holder_merges_while_it_steps_out_is_not_marked_ready(
    batch_of,
):
    ln, hub, _ = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    readied = []
    # The next holder merges the PR during the wait.
    refused = _refuse_once(ln, hub, _reads_7s_files, lambda: hub.merge_outside(OWN))

    def gh(*args, **kwargs):
        if args[:2] == ("pr", "ready"):
            readied.append(args)
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh=gh)
    land(ln)
    assert refused and readied == []
    assert hub.merged == []


def test_a_holder_whose_own_wait_lost_the_turn_stacks_no_batch(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    _refuse_once(ln, hub, _reads_master)
    land(ln)
    assert "going on without a turn" in capsys.readouterr().out
    assert hub.stacked == {} and hub.batch_prs == []
    assert hub.merged == [OWN]
    assert answers(the_line, "7") == [""]


def test_a_holder_whose_own_wait_lost_the_turn_merges_no_member(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    _refuse_once(ln, hub, lambda args: "{merged, sha: .merge_commit_sha}" in args)
    land(ln)
    assert "going on without a turn" in capsys.readouterr().out
    assert hub.merged == [OWN]
    assert "7" not in hub.ever_labelled
    assert answers(the_line, "7") == [""]


def test_a_holder_whose_ssh_session_ends_after_its_own_merge_merges_no_member(
    batch_of, capsys
):
    session = subprocess.Popen(["sleep", "60"], stdin=subprocess.PIPE, text=True)
    ln, hub, the_line = batch_of(drafts=("7", "9"), fakes=Fakes(turn=[session]))

    def gh(*args, **kwargs):
        done = hub.gh(*args, **kwargs)
        if hub.merged == [OWN] and session.poll() is None:
            session.kill()
            session.wait()
        return done

    ln.tools = replace(ln.tools, gh=gh)
    try:
        land(ln)
    finally:
        session.kill()
        session.communicate()
    assert hub.merged == [OWN]
    assert hub.full_runs == ["7", "9"]
    assert answers(the_line, "7", "9") == ["", ""]
    assert (
        "PR #7 is not merged (PR #7's merge gave the landing turn back because the ssh "
        "session that held it ended)" in capsys.readouterr().out
    )
