"""`triage_signal.fall_times` over generated counter histories.

The first version stamped every fall with the run's time, so a fix closed mid-window was
judged on falls from before it. These draw a counter's per-step rises, with resets, and check
that each fall is stamped at the step it rose in.
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.backprop_lib import triage_signal

STEP = 61.0
# Each step: the falls in it, and whether the counter restarted from zero before them.
_STEPS = st.lists(st.tuples(st.integers(0, 4), st.booleans()), max_size=40)


def _history(base: int, steps: list[tuple[int, bool]]):
    """The counter's samples, and the step time of each fall, newest first.

    A reset lands below the value before it; one at or above it reads as a rise to any reader,
    Prometheus' `increase()` included.
    """
    samples, expected, value = [(0.0, float(base))], [], base
    for i, (rise, reset) in enumerate(steps, 1):
        value = rise if reset and rise < value else value + rise
        samples.append((i * STEP, float(value)))
        expected += [i * STEP] * rise
    return samples, sorted(expected, reverse=True)


@given(base=st.integers(0, 50), steps=_STEPS)
def test_each_fall_is_stamped_at_the_step_its_counter_rose_in(base, steps):
    samples, expected = _history(base, steps)
    assert list(triage_signal.fall_times(samples)) == expected
