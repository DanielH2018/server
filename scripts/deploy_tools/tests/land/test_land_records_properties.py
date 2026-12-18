"""Properties of how the replay's records read a landing that hands off, over generated records.

A landing that hands off goes on in a fresh checkout's land.sh process, which starts from
Armed or from the state its parent handed off from. Wherever the hand-offs fall, the records
read the landing as they read the same landing run in one process. Wherever its runs fall, an
ask that held the turn without a run ahead of it is a draft exactly when its line into Queued
says so. Whatever the ledger line sums, each ask that held the turn drains what its own line
out of the turn names, at most its hold. A serial landing's span past its merge ends at its
release line, or a fixed margin past its verdict when it has none; any other landing's ends at
its verdict. A holder whose batch split carries the seconds from its first run in the turn to
its move out of Split. A landing's poll lasts the sleep between two polls and the work of a
stand, its time in the line past its sleeps spread over every stand, one more for each ask
than its ledger counts. A landing whose ledger counts too few polls to fit polls at the sleep.
An ask reads red exactly when it ended the landing with its own run red. A hold spans each
sign of it, a landing's read of it or a refusal in the turn of a PR it bars inside the merge
budgets that exits as a rule's refusal does, and no pass of the merge rules by such a PR; a
record with no sign holds no hold.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_records_properties.py
"""

from dataclasses import replace

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.landing_state import IN_TURN
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.ledger import Ledger, annotation_line
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.outcome import Verdict
from deploy_tools.land_lib.sim import records
from deploy_tools.land_lib.transitions import (
    hold_read,
    serial_released_line,
    transition_line,
)

# Landings' paths as the record shows them, each ending at its verdict.
PATHS = (
    ("armed", "queued", "holding", "testing", "merging", "merged", "resolving")
    + ("master-ci", "verdict"),
    ("armed", "own-run", "rejoining", "queued", "holding", "yielded", "queued")
    + ("holding", "testing", "merging", "merged", "resolving", "verdict"),
    ("armed", "queued", "ahead", "holding", "testing", "proving", "merging", "merged")
    + ("resolving", "master-ci", "promoting", "host-wait", "grading", "verdict"),
    ("armed", "queued", "merged", "resolving", "master-ci", "promoting", "verdict"),
)
PR = "10005"


def _line(
    before: str,
    after: str,
    at: float,
    draft: bool | None = None,
    drain: int = 0,
    kind: Kind = Kind.K8S,
) -> str:
    queued = after == "queued"
    move = transition_line(
        PR,
        before,
        after,
        at,
        "",
        kind if queued else None,
        draft if queued else None,
        drain,
    )
    return f"{at:.6f} daniel-box landing-annotation[1]: {move}"


def _ledger(verdict_at: float, drain_wait: int = 0) -> str:
    ledger = Ledger(pr=PR, t_start=0.0, turn_wait=120, drain_wait=drain_wait)
    line = annotation_line(ledger, 0, 100.0)
    return f"{verdict_at + 1:.6f} daniel-box landing-annotation[2]: {line}"


@st.composite
def _landing(draw: st.DrawFn) -> tuple[list[str], list[str]]:
    """One landing's lines run in one process, and the same landing split at hand-offs."""
    path = draw(st.sampled_from(PATHS))
    times, at = [], 0.0
    for _ in path:
        at += draw(st.integers(4, 600))
        times.append(at)
    cuts = sorted(draw(st.sets(st.integers(0, len(path) - 2), min_size=1, max_size=2)))
    whole = [_line("", path[0], times[0])]
    split = [_line("", path[0], times[0])]
    state = path[0]
    for index in range(1, len(path)):
        whole.append(_line(path[index - 1], path[index], times[index]))
        if index - 1 in cuts:
            split.append(_line(state, "handed-off", times[index] - 2))
            state = draw(st.sampled_from(sorted({"armed", path[index - 1]})))
            split.append(_line("", state, times[index] - 1))
        split.append(_line(state, path[index], times[index]))
        state = path[index]
    ledger = _ledger(times[-1])
    return [*whole, ledger], [*split, ledger]


@given(_landing())
def test_a_landing_split_at_hand_offs_reads_as_the_same_landing_run_in_one(lines):
    whole, split = lines
    (landing,) = records.landings(whole, -10, 10**6)
    assert landing.ledger_wait == 120
    assert records.landings(split, -10, 10**6) == [landing]


@given(
    st.sampled_from(PATHS), st.lists(st.integers(4, 600), min_size=14), st.booleans()
)
def test_an_ask_in_the_turn_is_a_draft_exactly_when_its_queued_line_says_so(
    path, gaps, draft
):
    times = [sum(gaps[: index + 1]) for index in range(len(path))]
    steps = list(zip(("", *path), path, times, strict=False))
    (flagged,) = records.landings([_line(*step, draft) for step in steps], -10, 10**6)
    (unflagged,) = records.landings([_line(*step) for step in steps], -10, 10**6)
    in_turn = [a.draft for a in flagged.asks if a.held is not None]
    assert in_turn == [draft] * len(in_turn) or "ahead" in path
    assert flagged.asks == tuple(
        replace(a, draft=b.draft)
        for a, b in zip(unflagged.asks, flagged.asks, strict=True)
    )


@given(
    st.sampled_from(PATHS[:3]),
    st.lists(st.integers(4, 600), min_size=14),
    st.lists(st.integers(1, 900), min_size=14),
)
def test_each_ask_drains_what_its_own_line_out_of_the_turn_names_up_to_its_hold(
    path, gaps, drains
):
    times = [sum(gaps[: index + 1]) for index in range(len(path))]
    steps = list(zip(("", *path), path, times, strict=False))
    named = [
        drain if before in IN_TURN and after not in IN_TURN else 0
        for (before, after, _), drain in zip(steps, drains, strict=False)
    ]
    lines = [
        _line(*step, drain=drain) for step, drain in zip(steps, named, strict=False)
    ]
    ledger = _ledger(times[-1], sum(named))
    (landing,) = records.landings([*lines, ledger], -10, 10**6)
    own = [drain for drain in named if drain]
    holds = [a.held for a in landing.asks if a.held is not None]
    assert [a.drain_wait for a in landing.asks] == [
        min(drain, held) for held, drain in zip(holds, own, strict=True)
    ]


@given(
    st.sampled_from(PATHS),
    st.lists(st.integers(4, 600), min_size=14),
    st.sampled_from(Kind),
    st.none() | st.integers(0, 2 * int(records.RELEASE_S * 1000)),
)
def test_a_serial_landing_is_past_its_merge_until_it_gave_the_serial_lock_up(
    path, gaps, kind, released_ms
):
    times = [sum(gaps[: index + 1]) for index in range(len(path))]
    steps = zip(("", *path), path, times, strict=False)
    lines = [_line(*step, kind=kind) for step in steps]
    verdict = times[-1]
    if released_ms is not None:
        at = verdict + released_ms / 1000
        line = serial_released_line(PR, at)
        lines.append(f"{at:.6f} daniel-box landing-annotation[1]: {line}")
    (landing,) = records.landings(lines, -10, 10**6)
    assert landing.past_merge
    if kind is not Kind.SERIAL:
        end = verdict
    elif released_ms is None or released_ms > records.RELEASE_S * 1000:
        end = verdict + records.UNLOGGED_RELEASE_S
    else:
        end = verdict + released_ms / 1000
    assert landing.past_merge[1] == pytest.approx(end, abs=1e-3)


_SPLITS = ("armed", "queued", "holding", "testing", "split", "testing", "merging")
_SPLITS += ("merged", "resolving", "master-ci", "verdict")


@given(st.booleans(), st.lists(st.integers(4, 600), min_size=11))
def test_a_holder_whose_batch_split_reads_as_the_seconds_from_its_first_run_to_its_own(
    split, gaps
):
    path = _SPLITS if split else PATHS[0]
    times = [sum(gaps[: index + 1]) for index in range(len(path))]
    steps = zip(("", *path), path, times, strict=False)
    (landing,) = records.landings([_line(*step) for step in steps], -10, 10**6)
    (ask,) = landing.asks
    assert ask.split == (times[5] - times[3] if split else None)


@given(st.integers(0, 400), st.floats(-5, MERGE_POLL_S), st.integers(1, 3))
@example(polls=1, work=17.0, asks=1)
def test_a_landings_poll_is_the_sleep_and_its_time_past_its_sleeps_over_every_stand(
    polls, work, asks
):
    # Each ask stands once more than it sleeps: `polls` sleeps and `polls + asks` stands.
    queued = (polls * MERGE_POLL_S + (polls + asks) * work) / asks
    landing = records.Landing(
        "daniel-box",
        PR,
        (records.Ask(0.0, queued),) * asks,
        ledger_wait=polls * MERGE_POLL_S,
    )
    fitted = polls >= records.FIT_POLLS
    spacing = MERGE_POLL_S + max(work, 0.0) if fitted else MERGE_POLL_S
    assert landing.poll_s == pytest.approx(spacing)


@given(st.sampled_from(list(Verdict)), st.lists(st.integers(4, 600), min_size=5))
def test_an_ask_reads_red_exactly_when_it_ended_the_landing_with_its_own_run_red(
    verdict, gaps
):
    path = ("armed", "queued", "holding", "testing", "verdict")
    times = [sum(gaps[: index + 1]) for index in range(len(path))]
    lines = [_line(*step) for step in zip(("", *path), path, times, strict=False)]
    lines[-1] = lines[-1].removesuffix("verdict=") + f"verdict={verdict}"
    (landing,) = records.landings(lines, -10, 10**6)
    (ask,) = landing.asks
    assert ask.red == (verdict == Verdict.PR_CI_RED)


# What a hold leaves in the record: a sign of it, a pass of the merge rules, or neither.
_HOLD_EVENTS = (
    "refused",
    "read",
    "passed",
    "other-refused",
    "late-refused",
    "failed-refused",
)


def _hold_event(what: str, pr: str, at: float) -> list[str]:
    """The lines of one landing, or one hold read, that leaves `what` in the record at `at`.

    A refusal ends with the ledger line of `slots.refuse_before_run`'s, exit 75 with no
    cause, except a `failed-refused` one, which exits 1 as a landing that fails does.
    """
    prefix = f"{at:.6f} daniel-box landing-annotation[1]: "
    if what == "read":
        logged = []
        hold_read(logged.append, pr, at, "DEPLOY_HOLD holds 'x'")
        return [prefix + logged[0]]
    kind = Kind.OTHER if what == "other-refused" else Kind.K8S
    started = at - 3 - (2 * CI_TIMEOUT_S if what == "late-refused" else 0)
    last = ("testing", "") if what == "passed" else ("verdict", Verdict.REFUSED)
    steps = [("", "armed", started, ""), ("armed", "queued", at - 2, "")]
    steps += [("queued", "holding", at - 1, ""), ("holding", *last[:1], at, last[1])]
    lines = [
        f"{when:.6f} daniel-box landing-annotation[1]: "
        + transition_line(
            pr, before, after, when, verdict, kind if after == "queued" else None
        )
        for before, after, when, verdict in steps
    ]
    if what == "passed":
        return lines
    ledger = Ledger(pr=pr, t_start=0.0, verdict=Verdict.REFUSED)
    rc = 1 if what == "failed-refused" else 75
    return [*lines, prefix + annotation_line(ledger, rc, 10.0)]


@given(st.lists(st.tuples(st.sampled_from(_HOLD_EVENTS), st.integers(5, 900))))
@example([("passed", 10), ("refused", 100), ("refused", 50), ("passed", 300)])
@example([("read", 10)])
def test_a_hold_spans_each_sign_of_it_and_no_pass_of_the_rules_it_bars(events):
    lines, at, seen = [], 0.0, {what: [] for what in _HOLD_EVENTS}
    for index, (what, gap) in enumerate(events):
        at += gap
        seen[what].append(at)
        lines += _hold_event(what, str(10300 + index), at)
    spans = records.holds(lines)
    signs = seen["refused"] + seen["read"]
    assert all(any(start <= t < end for start, end in spans) for t in signs)
    assert not any(start < p < end for p in seen["passed"] for start, end in spans)
    assert bool(spans) == bool(signs)
