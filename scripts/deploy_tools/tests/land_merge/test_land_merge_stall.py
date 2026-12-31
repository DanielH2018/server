"""The merge wait on a head whose CI no longer moves on its own, driven against a fake gh.

A draft-skipped head gets a draft toggle and a no-run-left head a re-run of its newest cancelled
run, once each per head. `test_land_stall_properties.py` holds the decision over generated polls;
these hold what the landing does with it.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_merge_stall.py
"""

import subprocess

import pytest

from _land_fakes import Fakes
from deploy_tools import ci_stall
from deploy_tools.land_lib import merge, stall
from deploy_tools.land_lib.outcome import Outcome
from test_land_merge import _wait


_SKIPPED = f"dead1234: no verdict after 0s — {ci_stall.DRAFT_SKIPPED}"


def _skipped_landing(landing, graces=3, is_draft=False, **fakes):
    """A landing whose head's CI reads skipped as a draft, polled thrice per grace."""
    fakes.setdefault("await_ci", [(75, _SKIPPED)])
    views = {"state,mergeable,headRefOid": _wait(["OPEN MERGEABLE dead"])}
    views.update(fakes.pop("gh_views", {}))
    return landing(
        Fakes(gh_views={**views, "isDraft": {"isDraft": is_draft}}, **fakes),
        merge_timeout=stall.GRACE_S * graces,
        merge_poll=stall.GRACE_S // 3,
    )


@pytest.mark.parametrize("is_draft, ends_early", [(False, True), (True, False)])
def test_a_head_ci_skipped_as_a_draft_ends_the_wait_once_the_pr_is_ready(
    landing, capsys, is_draft, ends_early
):
    """A ready PR whose head's only run had skipped as a draft waited out
    its whole budget. A PR still a draft gets its run once it is marked ready, so it waits.
    The ending's message is what tells the two apart, so it is asserted."""
    ln, _ = _skipped_landing(landing, is_draft=is_draft)
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "merge-timeout")
    assert ("gh pr ready --undo 999" in exc.value.error) is ends_early
    assert ("still OPEN after" in exc.value.error) is not ends_early
    assert capsys.readouterr().out.count(ci_stall.DRAFT_SKIPPED) == 1


def test_a_head_that_gets_its_run_within_30s_of_reading_skipped_is_not_named(
    landing, capsys
):
    """A head just marked ready reads as draft-skipped until GitHub registers the ready run."""
    states = ["OPEN MERGEABLE dead"] * 3 + ["MERGED MERGEABLE dead"]
    ln, _ = landing(
        Fakes(
            gh_views={"state,mergeable,headRefOid": _wait(states)},
            await_ci=[(75, _SKIPPED)] * 2 + [(0, "dead1234: green")],
        ),
        merge_poll=stall.ANNOUNCE_AFTER_S // 2,
    )
    merge.await_merge(ln)
    assert ci_stall.DRAFT_SKIPPED not in capsys.readouterr().out


def _ready_toggles(calls):
    return [c[1] for c in calls if c[0] == "gh" and c[1][:2] == ("pr", "ready")]


_DRAFT_RUN = {"id": 1, "status": "completed", "conclusion": "skipped"}


@pytest.mark.parametrize(
    "head_runs",
    [
        [_DRAFT_RUN],
        [_DRAFT_RUN, {"id": 2, "status": "completed", "conclusion": "cancelled"}],
    ],
    ids=["draft-run", "cancelled-ready-run"],
)
def test_a_ready_pr_whose_head_skipped_as_a_draft_is_converted_once_and_the_wait_goes_on(
    landing, capsys, head_runs
):
    """GitHub starts no run on the ready flip, so the landing converts the PR to draft
    and back itself. The second poll after the toggle reads a run, so the wait proceeds to the
    merge instead of ending merge-timeout. A ready run the draft run cancelled is past
    cancelling, so it does not stop the conversion."""
    states = ["OPEN MERGEABLE dead"] * 5 + ["MERGED MERGEABLE dead"]
    # One skipped poll per third of the grace, then the run the toggle started goes green.
    ln, calls = _skipped_landing(
        landing,
        gh_views={"state,mergeable,headRefOid": _wait(states)},
        await_ci=[(75, _SKIPPED)] * 4 + [(0, "dead1234: green")],
        head_runs=head_runs,
    )
    merge.await_merge(ln)
    assert _ready_toggles(calls) == [
        ("pr", "ready", "--undo", "999"),
        ("pr", "ready", "999"),
    ]
    assert "converting it to draft and back" in capsys.readouterr().out


@pytest.mark.parametrize(
    "head_runs",
    [
        [_DRAFT_RUN, {"id": 2, "status": "queued", "conclusion": None}],
        [_DRAFT_RUN, {"id": 2, "status": "in_progress", "conclusion": None}],
        [_DRAFT_RUN, {"id": 2, "status": "completed", "conclusion": "failure"}],
        [{"id": 2, "status": "completed", "conclusion": "cancelled"}],
        subprocess.CalledProcessError(1, "gh", stderr="HTTP 404: Not Found"),
        {"workflow_runs": []},
        ["not a run"],
    ],
    ids=[
        "queued",
        "in-progress",
        "failed",
        "cancelled-alone",
        "gh-fails",
        "not-a-list",
        "not-a-run",
    ],
)
def test_a_ready_run_or_an_unreadable_run_list_stops_the_conversion(landing, head_runs):
    """The ready run's gate has no check run until its jobs finish, so await_ci reads
    only the draft run's skipped gate, and converting cancelled the ready run on 6443 and 6531.
    The conversion is what cancels, so a runs read that fails or parses wrong also stops it."""
    ln, calls = _skipped_landing(landing, head_runs=head_runs)
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "merge-timeout")
    assert _ready_toggles(calls) == []


def test_a_failed_conversion_ends_merge_timeout_and_names_a_draft_left_behind(landing):
    ln, _ = _skipped_landing(landing, graces=10, gh_merge_rc=[0, 1])
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "merge-timeout")
    assert "left as a draft" in exc.value.error


_NO_RUN = f"dead1234: no verdict after 0s — {ci_stall.NO_RUN_LEFT}"
# Newest first, as GitHub lists them.
_CANCELLED_RUNS = [
    {"id": 5, "status": "completed", "conclusion": "cancelled"},
    {"id": 4, "status": "completed", "conclusion": "cancelled"},
]


def _reruns(calls):
    return [c[1] for c in calls if c[0] == "gh" and c[1][:2] == ("run", "rerun")]


def test_a_ready_head_with_no_run_left_re_runs_its_newest_cancelled_run_and_merges(
    landing,
):
    """A cancelled run is never re-run on its own, so the landing held the turn in silence
    until `merge_timeout`. It now re-runs the newest one, whose verdict the wait then merges on."""
    states = ["OPEN MERGEABLE dead"] * 5 + ["MERGED MERGEABLE dead"]
    ln, calls = _skipped_landing(
        landing,
        gh_views={"state,mergeable,headRefOid": _wait(states)},
        await_ci=[(75, _NO_RUN)] * 4 + [(0, "dead1234: green")],
        head_runs=_CANCELLED_RUNS,
    )
    merge.await_merge(ln)
    assert _reruns(calls) == [("run", "rerun", "5")]
    assert _ready_toggles(calls) == []


def test_a_run_in_progress_stops_the_re_run(landing):
    """A re-run in the same concurrency group would cancel the run still going."""
    ln, calls = _skipped_landing(
        landing,
        await_ci=[(75, _NO_RUN)],
        head_runs=[{"id": 6, "status": "in_progress", "conclusion": None}],
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "merge-timeout")
    assert _reruns(calls) == []
