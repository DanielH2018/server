"""A batch whose run starts before its landing's turn, under the `next` grant.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_batch_ahead.py

The landing that holds the turn publishes the commit its run tests beside the line, and one
waiting draft stacks its batch on that commit. `test_land_next_grant.py` has who is granted;
`test_land_batch.py` has how a batch forms, and the same fixture and model.
"""

import json
import os
import subprocess
from dataclasses import replace

import pytest

from _land_batch_fakes import OWN, answered, head_of, land, ticket_of, timed
from _land_fakes import Fakes
from deploy_tools.land_lib import batch_ahead, batch_stack, line, next_grant, slots
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.core.queue_state import Place
from lib.exit_codes import CI_RED

# The other landing's batch, which holds the turn while this landing's own PR waits.
AHEAD = ("5", "6")


def _waiting(batch_of, turns=(False, True), fetch_rc=(0,), **build):
    """PR 999 waiting for a turn that `AHEAD`'s landing holds, with 7 in the line behind it.

    Returns the landing, the repository model, the line and the tip the holder published.
    """
    ln, hub, the_line = batch_of(
        drafts=("7",),
        fakes=Fakes(turn=list(turns), fetch_rc=list(fetch_rc)),
        over={"6": {}},
        **build,
    )
    # 6 still stands in the line: its holder merges it, so no other landing stacks it.
    the_line("join", "6", head_of("6"), ticket_of("6"))
    tip = hub.tip_of(*AHEAD)
    the_line("publish", AHEAD[0], tip, *AHEAD)
    return ln, hub, the_line, tip


def _ask(ln):
    me = Place(OWN, head_of(OWN), 1)
    others = tuple(Place(pr, ticket=int(ticket_of(pr))) for pr in ("6", "7"))
    return batch_ahead.start_ahead(ln, me, others)


def _names(hub) -> list[str]:
    return [c[0] for c in hub.calls]


def _cancelled_trees(hub) -> list[frozenset[str]]:
    return [hub.tree(commit) for commit in hub.cancelled]


def _ahead_run_tree(hub, tip: str) -> frozenset[str]:
    """The tree of the run PR 999 started under the `next` grant, with 7 behind it."""
    return hub.tree(tip) | {head_of(OWN), head_of("7")}


def test_a_waiting_draft_stacks_its_batch_on_the_tip_the_holder_published(batch_of):
    ln, hub, _, tip = _waiting(batch_of)
    release, why = _ask(ln)

    assert release is not None and why == "" and "try_next" in _names(hub)
    # Stacked on the holder's tip, with the draft behind it, and without the holder's own 6.
    assert hub.tree(hub.branches[f"queue/{OWN}"]) == hub.tree(tip) | {
        head_of(OWN),
        head_of("7"),
    }
    assert hub.stacked[f"queue/{OWN}"] == [head_of(OWN), head_of("7")]
    (opened,) = hub.batch_prs
    assert batch_stack.members_line([OWN, "7"]) in opened["body"].splitlines()
    assert batch_stack.stacked_on_line(AHEAD) in opened["body"].splitlines()
    assert hub.merged == [] and hub.ever_labelled == set()


ROOM = queue_machine.JOB_CAP - queue_machine.RUN_PEAK_JOBS
OLD = queue_machine.RUN_FANOUT_S


def _busy(hub, the_line) -> None:
    hub.live_runs[1] = (OLD, ROOM + 1)


def _young(hub, the_line) -> None:
    # A run that lists two jobs so far, and may still create the rest of its peak.
    hub.live_runs[1] = (OLD - 1, 2)


def _unlisted(hub, the_line) -> None:
    hub.lists_the_tips_run = False


def _unreadable(hub, the_line) -> None:
    hub.live_runs[1] = (OLD, "not a count")


def _no_tip(hub, the_line) -> None:
    the_line("publish", AHEAD[0], line.NO_HEAD)


@pytest.mark.parametrize(
    ("state", "why"),
    [
        (_busy, "CI jobs are in flight"),
        (_young, "CI jobs are in flight"),
        (_unlisted, "CI jobs are in flight"),
        (_unreadable, "a read the grant needs failed"),
        (_no_tip, "published no commit to stack on"),
    ],
)
def test_a_draft_starts_no_run_past_the_job_cap_or_with_no_tip_to_stack_on(
    batch_of, state, why
):
    ln, hub, the_line, _ = _waiting(batch_of)
    state(hub, the_line)
    release, said = _ask(ln)
    assert release is None and why in said
    assert hub.stacked == {} and hub.batch_prs == [] and "try_next" not in _names(hub)


def test_a_draft_denied_next_says_why_once_and_records_it_for_the_status(
    batch_of, capsys
):
    ln, hub, the_line, _ = _waiting(batch_of, turns=(False, False, True))
    _busy(hub, the_line)
    land(ln)
    said = [
        text
        for text in capsys.readouterr().out.splitlines()
        if "no next grant: " in text
    ]
    assert len(said) == 1 and "CI jobs are in flight" in said[0]
    records = [json.loads(args[1]) for name, args, _ in hub.calls if name == "record"]
    assert any(
        r["state"] == State.QUEUED and r["reason"] == said[0].strip() for r in records
    )


def test_a_draft_starts_no_run_while_another_landing_holds_the_next_grant(batch_of):
    ln, hub, *_ = _waiting(batch_of)
    ln.tools = replace(ln.tools, try_slot=lambda names, cap: None)
    assert _ask(ln) == (None, "another landing holds the next grant")
    assert hub.stacked == {} and ln.ahead_run is None


def _releases(ln) -> list:
    """The lock names of each `next` grant `ln` gives back, in order."""
    released = []
    ln.tools = replace(
        ln.tools, try_slot=lambda names, cap: lambda: released.append(names)
    )
    return released


def test_a_grant_whose_run_does_not_start_is_given_back_in_the_same_poll(batch_of):
    # The draft's own head does not merge onto the batch ahead, so no run starts.
    ln, _, the_line, tip = _waiting(batch_of, conflicts=(head_of(OWN),))
    released = _releases(ln)
    release, why = _ask(ln)
    assert release is None and ln.ahead_run is None
    assert (
        released == [[next_grant.LOCK_NAME]] and "did not start; it asks again" in why
    )
    # A second failed start on the same tip holds the grant back until the tip changes.
    release, why = _ask(ln)
    assert release is None and f"did not start on {tip[:8]}" in why
    assert _ask(ln) == (None, why) and len(released) == 2
    the_line("publish", AHEAD[0], head_of(AHEAD[0]), AHEAD[0])
    assert _ask(ln)[0] is None and len(released) == 3


def test_a_start_that_crashed_once_starts_its_run_on_the_next_poll(batch_of):
    ln, hub, *_ = _waiting(batch_of, crash="POST git/refs")
    released = _releases(ln)
    assert _ask(ln)[0] is None and len(released) == 1
    hub._crash = ""
    release, why = _ask(ln)
    assert release is not None and ln.ahead_run is not None and why == ""


def _merging(hub, ln, *merged: str):
    """`ln.tools`, with the holder's batch merging `merged` during the landing's first sleep."""
    slept = []

    def sleep(seconds):
        if not slept:
            hub.merge_outside(*merged)
        slept.append(seconds)

    return replace(ln.tools, sleep=sleep)


def test_a_holder_keeps_the_run_it_started_once_master_holds_the_tip_it_stacked_on(
    batch_of, capsys
):
    ln, hub, _, tip = _waiting(batch_of)
    merged_at_release = []
    ln.tools = replace(
        _merging(hub, ln, *AHEAD),
        try_slot=lambda names, cap: lambda: merged_at_release.append(list(hub.merged)),
    )
    land(ln)

    # One batch, opened before the turn, and its PRs merge onto the holder's merged batch.
    assert len(hub.batch_prs) == 1 and hub.merged == [OWN, "7"]
    assert hub.tree(hub.master) == hub.tree(tip) | {head_of(OWN), head_of("7")}
    assert "keeping the run" in capsys.readouterr().out
    # A kept run's gate job may still be writing the members' tested-tree records.
    assert hub.cancelled == []
    # The grant ended, with the wait for the turn, before this landing merged anything.
    assert merged_at_release == [[]]
    assert f"queue/{OWN}" not in hub.branches


def test_a_kept_runs_seconds_beside_merged_count_from_before_the_holders_turn(batch_of):
    ln, hub, the_line, _ = _waiting(batch_of)
    ln.tools = _merging(hub, ln, *AHEAD)
    noted = timed(ln, hub)
    took = []
    try_turn = ln.tools.try_turn

    def noting_the_take():
        release = try_turn()
        if release:
            took.append(ln.tools.now())
        return release

    ln.tools = replace(ln.tools, try_turn=noting_the_take)
    land(ln)
    assert hub.merged == [OWN, "7"]
    assert noted["opened"] < took[0]
    tested_s = int(noted["7"] - noted["opened"])
    assert answered(the_line, "7") == line.Answer(line.MERGED, tested_s)


def test_a_draft_that_started_its_run_under_next_waits_in_ahead_until_its_turn(
    batch_of,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    ln, hub, *_ = _waiting(batch_of)
    ln.tools = _merging(hub, ln, *AHEAD)
    land(ln)
    *_, record = (
        json.loads(args[1]) for name, args, _ in hub.calls if name == "record"
    )
    passed = [h["state"] for h in record["history"]]
    assert passed[passed.index(State.QUEUED) :][:3] == [
        State.QUEUED,
        State.AHEAD,
        State.HOLDING,
    ]


def _second_poll(batch_of, holder_after_first_sleep, **build):
    """Land PR 999 over three polls, the holder acting on the line after the first sleep.

    Returns the landing's model, the tip of the run it started on the first poll, and for
    each release of a grant, the sleeps behind it and whether that run's branch still stood.
    """
    ln, hub, the_line, _ = _waiting(batch_of, turns=(False, False, True), **build)
    slept, first_tip, released = [], [], []

    def sleep(seconds):
        if not slept:
            first_tip.append(hub.branches[f"queue/{OWN}"])
            holder_after_first_sleep(hub, the_line)
        slept.append(seconds)

    def release():
        first_stands = hub.branches.get(f"queue/{OWN}") in first_tip
        released.append((len(slept), first_stands))

    ln.tools = replace(ln.tools, sleep=sleep, try_slot=lambda names, cap: release)
    land(ln)
    return hub, first_tip[0], released


def _red_and_own_head_published(hub, the_line) -> None:
    the_line("publish", AHEAD[0], head_of(AHEAD[0]), AHEAD[0])


def test_a_granted_landing_cancels_its_run_once_the_holder_tests_another_commit(
    batch_of, capsys
):
    hub, first_tip, released = _second_poll(batch_of, _red_and_own_head_published)
    out = capsys.readouterr().out
    assert "cancelling the run and giving the next grant up" in out
    # The second run, stacked on 5's head, stands for nothing at the turn: 5 never merged.
    assert hub.cancelled[0] == first_tip and len(set(hub.cancelled)) == 2
    # The first grant ended, its branch gone, on the poll that read the new commit, and a
    # second one was granted on that commit in the same poll, which ended with the wait.
    assert released == [(1, False), (2, False)]
    first, second, *_ = hub.batch_prs
    assert batch_stack.stacked_on_line(AHEAD) in first["body"]
    assert batch_stack.stacked_on_line(AHEAD[:1]) in second["body"]


def test_a_cancel_that_crashes_still_gives_the_grant_up_and_lands_the_pr(
    batch_of, capsys
):
    hub, _, released = _second_poll(
        batch_of, _red_and_own_head_published, crash="POST actions/runs/100/cancel"
    )
    assert (
        f"could not cancel PR #{OWN}'s run before its turn" in capsys.readouterr().out
    )
    assert released == [(1, False), (2, False)] and OWN in hub.merged


def _red_and_no_commit_published(hub, the_line) -> None:
    the_line("publish", AHEAD[0], "red")


def test_a_granted_landing_cancels_its_run_once_the_holder_publishes_its_batch_red(
    batch_of, capsys
):
    hub, first_tip, released = _second_poll(batch_of, _red_and_no_commit_published)
    assert "is red; cancelling the run and giving the next grant up" in (
        capsys.readouterr().out
    )
    assert hub.cancelled == [first_tip]
    # Dropped on the poll that read the record, with no second grant: red names no tip.
    assert released == [(1, False)] and len(hub.batch_prs) == 2


def _merged_and_no_tip_published(hub, the_line) -> None:
    hub.merge_outside(*AHEAD)
    the_line("publish", AHEAD[0], line.NO_HEAD)


def test_a_granted_landing_keeps_its_run_while_the_holder_publishes_no_commit(
    batch_of,
):
    hub, _, released = _second_poll(batch_of, _merged_and_no_tip_published)
    assert hub.cancelled == [] and released == [(2, True)]
    assert hub.merged == [OWN, "7"] and len(hub.batch_prs) == 1


def test_a_holder_whose_batch_is_green_publishes_its_batchs_tip_as_it_merges(
    batch_of,
):
    ln, hub, the_line = batch_of(drafts=("7",))
    tested = []

    def await_ci(sha, timeout, on_checks):
        tested.append(sha)
        return hub.await_ci(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=await_ci)
    published = _published_at_merge(ln, hub, the_line)
    batch_tip = next_grant.Tip(tested[0], (OWN, "7"))
    # One record per merge: the holder's own, then its member's.
    assert published == [batch_tip, batch_tip]


def test_a_holder_cancels_its_run_and_stacks_again_when_the_batch_ahead_did_not_all_merge(
    batch_of, capsys
):
    ln, hub, _, tip = _waiting(batch_of)
    ln.tools = _merging(hub, ln, AHEAD[0])
    land(ln)

    assert (
        "cancelling the run, and the batch is stacked again" in capsys.readouterr().out
    )
    assert _cancelled_trees(hub) == [_ahead_run_tree(hub, tip)]
    first, second = hub.batch_prs
    assert batch_stack.stacked_on_line(AHEAD) in first["body"]
    assert "Stacked on:" not in second["body"]
    # The second stack is on master, with the PR of the batch ahead that did not merge.
    assert hub.merged == [OWN, "6", "7"]
    assert hub.tree(hub.master) == {head_of(p) for p in (*AHEAD, OWN, "7")}


def test_a_holder_whose_code_the_batch_ahead_outdated_drops_its_run_with_members(
    batch_of, capsys
):
    ln, hub, _, tip = _waiting(batch_of)
    # The landing's code is master's until the batch ahead merges.
    ln.tools = replace(
        _merging(hub, ln, *AHEAD),
        stale_code=lambda base: ["land.py"] if hub.tree(hub.master) else [],
    )
    land(ln)
    assert "stands for nothing: its landing code is older" in capsys.readouterr().out
    assert _cancelled_trees(hub) == [_ahead_run_tree(hub, tip)]
    # Its members merge under no code but master's, so it lands its own PR alone.
    assert hub.merged == [OWN] and hub.ever_labelled == set()


def test_a_holder_whose_master_read_fails_cancels_its_run_and_stacks_again(
    batch_of, capsys
):
    ln, hub, _, tip = _waiting(batch_of, refuse="GET commits/master")
    ln.tools = _merging(hub, ln, *AHEAD)
    land(ln)
    assert "could not keep the run" in capsys.readouterr().out
    assert _cancelled_trees(hub) == [_ahead_run_tree(hub, tip)]
    assert len(hub.batch_prs) == 2


def test_a_holder_whose_fetch_fails_before_its_runs_test_cancels_the_run(
    batch_of, capsys
):
    ln, hub, _, tip = _waiting(batch_of, fetch_rc=(0, 1, 1, 1, 0))
    ln.tools = _merging(hub, ln, *AHEAD)
    land(ln)
    assert "the landing batch failed" in capsys.readouterr().out
    assert _cancelled_trees(hub) == [_ahead_run_tree(hub, tip)]
    assert hub.merged == [OWN] and hub.ever_labelled == set()


def test_a_holder_whose_kept_run_fails_while_tested_cancels_nothing(batch_of, capsys):
    ln, hub, _, _ = _waiting(batch_of)
    waits = []

    def await_ci(sha, timeout, on_checks):
        waits.append(sha)
        if len(waits) == 1:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="Bad Gateway")
        return hub.await_ci(sha, timeout, on_checks)

    ln.tools = replace(_merging(hub, ln, *AHEAD), await_ci=await_ci)
    land(ln)
    assert "keeping the run" in capsys.readouterr().out
    assert hub.cancelled == []


def test_a_landing_that_goes_on_without_the_turn_cancels_the_run_it_started(batch_of):
    ln, hub, _, tip = _waiting(
        batch_of, turns=(False,), opts={"merge_timeout": 600, "merge_poll": 600}
    )
    land(ln)
    assert len(hub.batch_prs) == 1 and f"queue/{OWN}" not in hub.branches
    assert _cancelled_trees(hub) == [_ahead_run_tree(hub, tip)]
    # Its PR merges on its own run, with no label from a batch.
    assert hub.merged == [OWN] and hub.ever_labelled == set()


def test_a_landing_that_still_holds_next_is_refused_before_its_merge(landing):
    ln, _ = landing(Fakes())
    ln.give_up_next = lambda: None
    with pytest.raises(Outcome) as refused:
        slots.refuse_before_merge(ln, head_of(OWN))
    assert "holds the next grant" in refused.value.error
    ln.give_up_next = None
    slots.refuse_before_merge(ln, head_of(OWN))


def test_a_holder_publishes_its_batchs_tip_for_its_run_and_none_once_it_ends(batch_of):
    ln, hub, the_line = batch_of(drafts=("7",))
    during = []

    def await_ci(sha, timeout, on_checks):
        during.append((sha, the_line("tip")))
        return hub.await_ci(sha, timeout, on_checks)

    ln.tools = replace(ln.tools, await_ci=await_ci)
    land(ln)
    tip, published = during[0]
    assert published.split() == [OWN, tip, OWN, "7"]
    assert next_grant.read(the_line) is None


def _published_at_merge(ln, hub, the_line, updated: str = "") -> list:
    """Land `ln`, and return the tip its record names as it merges.

    `updated` is the head the branch update makes, when the landing updates its branch.
    """
    during = []

    def gh(*args, **kwargs):
        if updated and args[-3].endswith("/update-branch"):
            hub.prs[OWN]["headRefOid"] = updated
            return subprocess.CompletedProcess(args, 0, "", "")
        if "PUT" in args and args[3].endswith("/merge"):
            during.append(next_grant.read(the_line))
        return hub.gh(*args, **kwargs)

    ln.tools = replace(ln.tools, gh=gh)
    land(ln)
    return during


def test_a_holder_with_no_batch_publishes_the_head_its_branch_update_made(batch_of):
    updated = "d" * 40
    ln, hub, the_line = batch_of(fakes=Fakes(compare=[["docs/other.md"]]))
    assert _published_at_merge(ln, hub, the_line, updated) == [
        next_grant.Tip(updated, (OWN,))
    ]
    assert next_grant.read(the_line) is None


def test_a_holder_with_no_batch_publishes_its_head_when_it_holds_masters_tip(
    batch_of,
):
    ln, hub, the_line = batch_of(fakes=Fakes(behind_by=0))
    assert _published_at_merge(ln, hub, the_line) == [
        next_grant.Tip(head_of(OWN), (OWN,))
    ]


def test_a_holder_whose_head_is_behind_master_with_no_path_moved_publishes_none(
    batch_of,
):
    ln, hub, the_line = batch_of(fakes=Fakes(behind_by=3))
    assert _published_at_merge(ln, hub, the_line) == [None]


def test_a_red_batchs_holder_with_no_commit_of_its_own_publishes_red_as_it_merges(
    batch_of,
):
    # Behind master with no path moved, the holder never publishes its own run's commit.
    ln, hub, the_line = batch_of(
        drafts=("7",), run=[(CI_RED, "CI RED")], fakes=Fakes(behind_by=3)
    )
    assert _published_at_merge(ln, hub, the_line) == [next_grant.RED]
    assert next_grant.read(the_line) is None


def test_the_jobs_in_flight_are_the_unfinished_jobs_of_every_live_run(batch_of):
    ln, hub, the_line = batch_of()
    tip = next_grant.Tip("a" * 40, ("5",))
    hub.live_runs.update({11: (OLD, 4), 12: (OLD, 0), 13: (2 * OLD, 9)})
    assert next_grant.jobs_in_flight(ln, the_line, tip) == 13
    # A run that may still create jobs counts as a run's peak, and so does the tip's own
    # run while GitHub lists none for it.
    hub.live_runs[14] = (OLD - 1, 3)
    assert (
        next_grant.jobs_in_flight(ln, the_line, tip) == 13 + queue_machine.RUN_PEAK_JOBS
    )
    hub.lists_the_tips_run = False
    assert (
        next_grant.jobs_in_flight(ln, the_line, tip)
        == 13 + 2 * queue_machine.RUN_PEAK_JOBS
    )


def test_the_jobs_in_flight_are_written_beside_the_line_for_the_deploy_ui(
    batch_of, tmp_path
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    ln, hub, the_line = batch_of()
    hub.live_runs.update({11: (OLD, 4), 13: (2 * OLD, 9)})
    next_grant.jobs_in_flight(ln, the_line, next_grant.Tip("a" * 40, ("5",)))
    assert (tmp_path / "line" / f"jobs.{os.getuid()}").read_text() == "13\n"


@pytest.mark.parametrize(
    "record",
    ["5 -", "5 not-a-commit 5", f"5 {'a' * 40}", f"5 {'a' * 40} five", ""],
)
def test_a_record_that_names_no_commit_and_its_prs_is_no_tip(tmp_path, record):
    (tmp_path / "tip.0").write_text(record)
    assert next_grant.read(line.here(tmp_path)) is None
