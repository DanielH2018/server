"""The verdicts a landing may end with in each state, and the check that holds a landing to them.

`ENDS` is the one table. `Landing.die` and `Landing.finish` raise a landing's verdict from many
sites, and each site runs inside some state of `core.landing_state.State`. A site that moves to
another state, or a state that gains a way to end, changes a row here.

`refused` is in every row but `verdict`'s: a read that fails ends the landing with exit 1 in
whatever state it runs, and `Outcome` names that end `refused`.

The states of the merge wait share one row. `landing_machine.step` polls the PR in each of
them, and any poll can read a conflict, a red run or a spent budget.
"""

import warnings

from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import Verdict

_REFUSED = frozenset({Verdict.REFUSED})
_MERGE_WAIT = _REFUSED | {
    Verdict.MERGE_CONFLICT,
    Verdict.PR_CI_RED,
    Verdict.MERGE_TIMEOUT,
}

ENDS: dict[State, frozenset[Verdict]] = {
    State.ARMED: _MERGE_WAIT,
    State.OWN_RUN: _MERGE_WAIT,
    State.QUEUED: _MERGE_WAIT,
    State.AHEAD: _MERGE_WAIT,
    State.HOLDING: _MERGE_WAIT,
    State.YIELDED: _MERGE_WAIT,
    State.TESTING: _MERGE_WAIT,
    State.SPLIT: _MERGE_WAIT,
    State.PROVING: _MERGE_WAIT,
    State.MERGING: _MERGE_WAIT,
    State.REJOINING: _MERGE_WAIT,
    State.NO_TURN: _MERGE_WAIT,
    State.MERGED: _REFUSED,
    # The landing in the fresh checkout or the lander unit names every other verdict. These
    # ends are outside `pipeline.run`: `land._refuse_unstarted` and `handoff._stopped`.
    State.HANDED_OFF: _REFUSED | {Verdict.HANDOFF_TIMEOUT},
    State.RESOLVING: _REFUSED | {Verdict.NOTHING_TO_DEPLOY},
    State.MASTER_CI: _REFUSED
    | {
        Verdict.CI_RED,
        Verdict.CI_TIMEOUT,
        Verdict.CI_UNPROVEN,
        # The merge commit's render named no host, and the PR reaches nothing else.
        Verdict.NOTHING_TO_DEPLOY,
    },
    State.PROMOTING: _REFUSED
    | {
        Verdict.DEPLOY_FAILED,
        Verdict.DEFERRED,
        Verdict.NEEDS_MANUAL_APPLY,
        Verdict.NOTHING_TO_DEPLOY,
    },
    State.HOST_WAIT: _REFUSED
    | {Verdict.DEPLOY_FAILED, Verdict.DEFERRED, Verdict.UNBUILT},
    State.GRADING: _REFUSED
    | {
        Verdict.SETTLED,
        Verdict.INTENDED_OUTAGE,
        Verdict.UNHEALTHY,
        Verdict.DEFERRED,
        Verdict.NEEDS_MANUAL_APPLY,
    },
    State.VERDICT: frozenset(),
}


class UnlistedVerdict(UserWarning):
    """A landing ended with a verdict that `ENDS` does not list for its state."""


def check(state: State | None, verdict: str | None) -> None:
    """Warn when a landing in `state` ends `verdict` and `ENDS` does not list it there.

    A warning and not an error: the landing keeps the verdict it reached. The test suite
    turns every warning into a failure.

    Args:
        state: The landing's state as it ended. None is a landing that entered no state: it
            polls for a merge made elsewhere, which is the merge wait. A client of a lander
            unit passes `State.HANDED_OFF`.
        verdict: The verdict it ended with. None is an end that names none, a usage error.
    """
    if verdict is None:
        return
    listed = _MERGE_WAIT if state is None else ENDS[state]
    if verdict not in listed:
        warnings.warn(
            f"a landing ended `{verdict}` in state `{state or 'none'}`, which lists only "
            f"{', '.join(sorted(listed)) or 'no verdict'}; add the verdict to that state's "
            "row of verdict_map.ENDS, or move the site that raised it",
            UnlistedVerdict,
            stacklevel=2,
        )
