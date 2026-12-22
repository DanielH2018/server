"""`merge.await_merge` carries out only what `step` decides, over random merge waits.

A scenario is what every boundary of one merge wait answers (`_merge_wait_scenarios`), and
`_merge_wait_runs` runs the driver and the model over it.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_merge_wait_machine.py
"""

import random

from hypothesis import assume, given
from hypothesis import strategies as st

from _merge_wait_scenarios import HEAD, Scenario, TurnBy, scenario
from _merge_wait_runs import Run, modelled, performed, trace
from deploy_tools.land_lib.core import landing_actions as a
from deploy_tools.land_lib.core import landing_machine
from lib.exit_codes import CI_GREEN, CI_PENDING
from deploy_tools.land_lib.core.landing_state import (
    Ci,
    LandingState,
    Point,
    Poll,
    Setup,
    State,
)

_SETUP = Setup(
    pr="1",
    merge_timeout=300,
    merge_poll=30,
    turn_poll=10,
    direct=True,
    stuck_after_s=600,
)


def _first_difference(want: list, got: list) -> str:
    at = next(
        (i for i, (w, g) in enumerate(zip(want, got, strict=False)) if w != g),
        min(len(want), len(got)),
    )
    return f"action {at}: step returned {want[at : at + 1]}, the driver did {got[at : at + 1]}"


def _driven(sc: Scenario) -> tuple[list[str], list[Run]]:
    """The trace of `sc`, and every merge wait the driver ran to produce it."""
    with performed() as runs:
        lines = trace(sc)
    return lines, runs


def _assert_the_model_takes_the_drivers_actions(runs: list[Run]) -> None:
    assert runs
    for run in runs:
        want = modelled(run)
        assert run.actions == want, _first_difference(want, run.actions)


@given(st.randoms(use_true_random=False))
def test_the_driver_carries_out_what_step_returns_for_a_fresh_scenario(rng):
    _, runs = _driven(scenario(rng))
    _assert_the_model_takes_the_drivers_actions(runs)


def test_the_scenarios_reach_every_action_and_every_end():
    """Non-vacuity: scenarios that never reached a call could not show the driver makes it."""
    drawn = [scenario(random.Random(seed)) for seed in range(200)]
    driven = [_driven(sc) for sc in drawn]
    # A fake a scenario misconfigured crashes every wait the same way.
    assert not [lines[-1] for lines, _ in driven if lines[-1].startswith("raised ")]
    done = [x for _, runs in driven for run in runs for x in run.actions]
    seen = {f"end {x.end}" if isinstance(x, a.Die) else type(x).__name__ for x in done}
    actions = {kind.__name__ for kind in a.Action.__value__.__args__} - {"Die"}
    ends = {f"end {end}" for end in a.End}
    assert not (actions | ends) - seen, sorted((actions | ends) - seen)
    assert {sc.turn_by for sc in drawn} == set(TurnBy)
    batches = set().union(*(_batch_takes(lines) for lines, _ in driven))
    assert {"green", "not green", "failed"} <= batches, batches


def _states(run: Run) -> list[LandingState]:
    """Each state the model reaches on `run`'s answers, before the call that ends the wait."""
    s, todo = landing_machine.start(run.first)
    done, states = len(todo), []
    while done <= len(run.answers) and not isinstance(todo[-1], a.ENDS):
        states.append(s)
        s, todo = landing_machine.step(s, run.answers[done - 1])
        done += len(todo)
    return states


@given(st.randoms(use_true_random=False))
def test_a_wait_that_gave_up_a_lost_serial_lock_polls_again_before_any_merge(rng):
    """The poll leads back to `RefuseBeforeMerge`, whose rules take the serial lock again."""
    _, runs = _driven(scenario(rng))
    at_locks = [s for run in runs for s in _states(run) if s.awaiting is Point.LOCKS]
    assume(at_locks)
    for s in at_locks:
        _, todo = landing_machine.step(s, a.Answer(True))
        assert not any(isinstance(x, a.Merge) for x in todo), todo
        assert todo[-1] == a.ReadView(), todo


def _batch_takes(lines: list[str]) -> set[str]:
    """How a trace's take formed a batch: a `green` or `not green` run, or `failed`.

    A run counts only beside the call that opens the batch's pull request, since a take that
    formed no batch has no run to read.
    """
    takes = {"failed"} if any("the landing batch failed" in x for x in lines) else set()
    opened = '"POST" "repos/{owner}/{repo}/pulls"'
    if any(opened in x and '"head=queue/' in x for x in lines):
        runs = {
            "green": "the batch is green after",
            "not green": "the batch is not green",
        }
        takes |= {take for take, said in runs.items() if any(said in x for x in lines)}
    return takes


def _green_in_turn() -> LandingState:
    poll = Poll(pr_state="OPEN", head="h1", ci=Ci.GREEN, line="CI green")
    return LandingState(
        setup=_SETUP, awaiting=Point.TESTED, poll=poll, in_turn=True, asked=True
    )


def test_a_head_a_batch_tested_merges_after_a_step_out_of_the_turn():
    """*No discarded proof*: a green batch run on master's tip is never thrown away."""
    _, actions = landing_machine.step(
        _green_in_turn(), a.Tested(tested=True, interrupted=True)
    )
    assert actions == [a.KeepLocks()]


def test_an_untested_head_rejoins_after_a_step_out_of_the_turn():
    _, actions = landing_machine.step(
        _green_in_turn(), a.Tested(tested=False, interrupted=True)
    )
    assert actions == [a.RejoinInTurn("h1", conflicting=False)]


# A draft takes the turn for its run, then reads CI refused for the rate. The wait out of the
# turn asks for it again and gets no answer but no, so it goes on without one.
_RETAKE_FAILS = Scenario(
    polls=[("OPEN", "MERGEABLE", HEAD)],
    start_draft=True,
    ci=[(-1, "30"), (CI_PENDING, "CI pending")],
    turn=[True, False],
    merge_timeout=60,
    merge_poll=30,
    turn_by=TurnBy.HELD,
)


def test_a_wait_whose_retake_of_the_turn_fails_enters_no_state_of_the_turn():
    lines, _ = _driven(_RETAKE_FAILS)
    moves = [line.split(" to=")[1].split()[0] for line in lines if " to=" in line]
    assert moves[moves.index("yielded") :] == ["yielded", "queued", "no-turn"]


def test_a_wait_whose_retake_of_the_turn_fails_reads_no_turn():
    _, runs = _driven(_RETAKE_FAILS)
    run = runs[0]
    s, todo = landing_machine.start(run.first)
    done = len(todo)
    held = []
    while not isinstance(todo[-1], a.WaitOutRateLimit):
        held.append(s.in_turn)
        s, todo = landing_machine.step(s, run.answers[done - 1])
        done += len(todo)
    s, _ = landing_machine.step(s, run.answers[done - 1])
    assert True in held, "the wait never held the turn"
    assert s.in_turn is False


def test_a_batch_member_reads_its_holders_turn_not_its_own():
    member = Scenario(
        polls=[("OPEN", "MERGEABLE", HEAD), ("MERGED", "UNKNOWN", HEAD)],
        ci=[(CI_PENDING, "CI pending"), (CI_GREEN, "CI green")],
        turn_by=TurnBy.MEMBER,
        tested=True,
    )
    _, runs = _driven(member)
    assert a.Enter(State.PROVING) in runs[0].actions
