"""`sweep_signal.find_gaps` over generated sweep histories.

The first version counted every failed run in the window, so a file fixed and then green kept
its gap until its failures aged out. These draw nights of red and green runs and check that a
green run resets every count.
"""

from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from dev.backprop_lib import sweep_signal
from dev.backprop_lib.sweep_signal import Failure, SweepRun

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
HOUR = 3600.0
FILES = ("tests/a/test_x.py", "tests/a/test_y.py", "tests/a/_helper.py")

# Each run: whether it failed, and the files its failures raised in.
_RUNS = st.lists(st.tuples(st.booleans(), st.sets(st.sampled_from(FILES))), max_size=12)


def _history(steps) -> list[SweepRun]:
    """One run per step, a day apart, the last step the newest."""
    runs = []
    for i, (failed, files) in enumerate(reversed(steps)):
        failures = tuple(Failure(f"{p}::test_it", p, 1, "boom") for p in sorted(files))
        created = NOW - HOUR - 24 * HOUR * i
        runs.append(SweepRun(i, created, failed, failures if failed else ()))
    return runs


@given(older=_RUNS, newer=_RUNS)
def test_runs_before_a_green_run_do_not_change_the_gaps(older, newer):
    green = [(False, set())]
    with_older = _history(older + green + newer)
    without = _history(green + newer)
    assert sweep_signal.find_gaps(with_older, NOW) == sweep_signal.find_gaps(
        without, NOW
    )


@given(steps=_RUNS)
def test_a_newest_green_run_clears_every_gap(steps):
    runs = _history(steps + [(False, set())])
    assert sweep_signal.find_gaps(runs, NOW) == []
