"""Properties of how the replay's records read a landing that hands off, over generated records.

A landing that hands off goes on in a fresh checkout's land.sh process, which starts from
Armed or from the state its parent handed off from. Wherever the hand-offs fall, the records
read the landing as they read the same landing run in one process.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_records_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.ledger import Ledger, annotation_line
from deploy_tools.land_lib.sim import records
from deploy_tools.land_lib.transitions import transition_line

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


def _line(before: str, after: str, at: float) -> str:
    kind = Kind.K8S if after == "queued" else None
    move = transition_line(PR, before, after, at, "", kind)
    return f"{at:.6f} daniel-box landing-annotation[1]: {move}"


def _ledger(verdict_at: float) -> str:
    line = annotation_line(Ledger(pr=PR, t_start=0.0, turn_wait=120), 0, 100.0)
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
