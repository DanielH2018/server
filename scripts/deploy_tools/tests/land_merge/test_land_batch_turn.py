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
from deploy_tools.land_lib import pr_json
from lib import gh_rate_limit
from lib.exit_codes import CI_PENDING

LIMITED = subprocess.CalledProcessError(
    1, "gh", stderr="gh: You have exceeded a secondary rate limit. (HTTP 403)"
)


def test_the_turn_is_taken_and_given_up_on_lines_stamped_with_the_landings_clock(
    batch_of, capsys
):
    ln, *_ = batch_of(drafts=("7",))
    ln.tools = replace(ln.tools, now=lambda: 1796308083.0)
    land(ln)
    out = capsys.readouterr().out
    assert "  2026-12-03T14:28:03Z took the landing turn after 0s\n" in out
    assert "  2026-12-03T14:28:03Z testing #999 #7 in one run" in out
    assert "  2026-12-03T14:28:03Z giving the landing turn up\n" in out


def test_a_holder_stacks_its_batch_only_once_it_holds_the_turn_again(batch_of):
    ln, hub, _ = batch_of(drafts=("7",))
    refused = []

    def gh_json(*args, **kwargs):
        # The batch reads master's tip before it stacks on it, and GitHub refuses that once.
        if "repos/{owner}/{repo}/git/ref/heads/master" in args and not refused:
            refused.append(args)
            raise LIMITED
        if args[2:4] == ("POST", "repos/{owner}/{repo}/git/refs"):
            hub.calls.append(("stack", (), {}))
        return hub.gh_json(*args, **kwargs)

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


def test_a_holder_whose_turn_a_rate_limit_wait_lost_forms_no_batch(batch_of, capsys):
    ln, hub, _ = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    refusals = iter(range(gh_rate_limit.WAITS + 2))

    def gh_json(*args, **kwargs):
        if "files,headRefOid" in args and next(refusals, None) is not None:
            raise LIMITED
        return hub.gh_json(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
    land(ln)
    assert "going on without a turn" in capsys.readouterr().out
    assert hub.stacked == {} and hub.batch_prs == []
    assert hub.merged == [OWN]


def test_a_members_rate_limit_wait_gives_the_turn_back_and_forms_no_batch(batch_of):
    ln, hub, the_line = batch_of(drafts=("7",))
    refused = []

    def gh_json(*args, **kwargs):
        # The holder reads PR 7's files while it checks 7 for the batch; GitHub refuses once.
        if args[:3] == ("pr", "view", "7") and "files,headRefOid" in args:
            if not refused:
                refused.append(args)
                raise LIMITED
        return hub.gh_json(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
    land(ln)
    order = [c[0] for c in hub.calls if c[0] in ("try_turn", "release_turn", "sleep")]
    assert order[:3] == ["try_turn", "release_turn", "sleep"]
    assert hub.stacked == {} and hub.batch_prs == []
    assert hub.merged == [OWN]
    assert answers(the_line, "7") == [""]


def test_a_holder_whose_turn_a_members_wait_lost_updates_its_branch_before_its_run(
    batch_of, capsys
):
    # Master changed the PR's path before the update, and nothing after it.
    moved = Fakes(
        turn=[True, False],
        compare=[["docs/notes.md"], []],
        pr_files=[{"filename": "docs/notes.md", "status": "modified"}],
    )
    ln, hub, _ = batch_of(drafts=("7",), fakes=moved)
    refused = []

    def gh_json(*args, **kwargs):
        # GitHub refuses PR 7's file read once; after that wait another landing holds the turn.
        if args[:3] == ("pr", "view", "7") and "files,headRefOid" in args:
            if not refused:
                refused.append(args)
                raise LIMITED
        return hub.gh_json(*args, **kwargs)

    updated = "e" * 40
    order = []

    def gh(*args, **kwargs):
        if args[-3].endswith("/update-branch"):
            order.append("update")
            hub.prs[OWN]["headRefOid"] = updated
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ("pr", "ready"):
            order.append("ready")
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json, gh=gh)
    land(ln)
    assert "going on without a turn" in capsys.readouterr().out
    assert order == ["update", "ready"]
    assert hub.stacked == {} and hub.merged == [OWN]
    assert hub.trees[hub.master] == {updated}


def test_a_draft_the_next_holder_merges_while_it_steps_out_is_not_marked_ready(
    batch_of,
):
    ln, hub, _ = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    refused, readied = [], []

    def gh_json(*args, **kwargs):
        # GitHub refuses PR 7's file read once; during that wait the next holder merges the PR.
        if args[:3] == ("pr", "view", "7") and "files,headRefOid" in args:
            if not refused:
                refused.append(args)
                hub.merge_outside(OWN)
                raise LIMITED
        return hub.gh_json(*args, **kwargs)

    def gh(*args, **kwargs):
        if args[:2] == ("pr", "ready"):
            readied.append(args)
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json, gh=gh)
    land(ln)
    assert refused and readied == []
    assert hub.merged == []


def test_a_holder_whose_own_wait_lost_the_turn_stacks_no_batch(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    refused = []

    def gh_json(*args, **kwargs):
        if "repos/{owner}/{repo}/git/ref/heads/master" in args and not refused:
            refused.append(args)
            raise LIMITED
        return hub.gh_json(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
    land(ln)
    assert "going on without a turn" in capsys.readouterr().out
    assert hub.stacked == {} and hub.batch_prs == []
    assert hub.merged == [OWN]
    assert answers(the_line, "7") == [""]


def test_a_member_merges_only_once_the_holder_holds_the_turn_again(batch_of):
    ln, hub, _ = batch_of(drafts=("7",))
    refused = []

    def gh_json(*args, **kwargs):
        # The holder reads its own merge commit before the first member's merge.
        if "{merged, sha: .merge_commit_sha}" in args and not refused:
            refused.append(args)
            raise LIMITED
        return hub.gh_json(*args, **kwargs)

    def gh(*args, **kwargs):
        if "PUT" in args and args[3].endswith("/merge"):
            hub.calls.append(("merge", (args[3].split("/")[-2],), {}))
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json, gh=gh)
    land(ln)
    order = [
        c[0] if c[0] != "merge" else f"merge {c[1][0]}"
        for c in hub.calls
        if c[0] in ("try_turn", "release_turn", "sleep", "merge")
    ]
    assert order[order.index(f"merge {OWN}") :] == [
        f"merge {OWN}",
        "release_turn",
        "sleep",
        "try_turn",
        "merge 7",
        "release_turn",
    ]
    assert hub.merged == [OWN, "7"]


def test_a_members_rate_limit_wait_in_its_merge_gives_the_turn_back_and_ends_the_batch(
    batch_of,
):
    ln, hub, the_line = batch_of(drafts=("7", "9"))
    polled = pr_json.rest_filter("state,mergeable,headRefOid")
    refused = []

    def gh_json(*args, **kwargs):
        # PR 7's merge wait polls it once it is labelled and ready; GitHub refuses that once.
        ready = not hub.prs["7"]["isDraft"]
        if ready and "repos/{owner}/{repo}/pulls/7" in args and polled in args:
            if not refused:
                refused.append(args)
                raise LIMITED
        return hub.gh_json(*args, **kwargs)

    def gh(*args, **kwargs):
        if "PUT" in args and args[3].endswith("/merge"):
            hub.calls.append(("merge", (args[3].split("/")[-2],), {}))
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json, gh=gh)
    land(ln)
    order = [
        c[0] if c[0] != "merge" else f"merge {c[1][0]}"
        for c in hub.calls
        if c[0] in ("try_turn", "release_turn", "sleep", "merge")
    ]
    assert order[order.index(f"merge {OWN}") :] == [
        f"merge {OWN}",
        "release_turn",
        "sleep",
        "try_turn",
        "release_turn",
    ]
    assert hub.merged == [OWN]
    # PR 7 was labelled and marked ready, so it gets a full run before anything lands it.
    assert hub.full_runs == ["7"] and hub.labels["7"] == set()
    assert answers(the_line, "7", "9") == ["", ""]


def test_a_holder_whose_own_wait_lost_the_turn_merges_no_member(batch_of, capsys):
    ln, hub, the_line = batch_of(drafts=("7",), fakes=Fakes(turn=[True, False]))
    refused = []

    def gh_json(*args, **kwargs):
        if "{merged, sha: .merge_commit_sha}" in args and not refused:
            refused.append(args)
            raise LIMITED
        return hub.gh_json(*args, **kwargs)

    ln.tools = replace(ln.tools, gh_json=gh_json)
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
    assert hub.full_runs == ["7"]
    assert answers(the_line, "7", "9") == ["", ""]
    assert (
        "PR #7 is not merged (PR #7's merge gave the landing turn back because the ssh "
        "session that held it ended)" in capsys.readouterr().out
    )
