"""Properties of `stats_lib.initial_cursor`, the start of the first Loki query after a start."""

import stats_lib
from hypothesis import example, given
from hypothesis import strategies as st

SECOND_NS = 10**9
BACKFILL_DAYS = 28
WINDOW_NS = BACKFILL_DAYS * 86400 * SECOND_NS
LOKI_MAX_QUERY_NS = 721 * 3600 * SECOND_NS


@given(
    # Whole seconds, so the function's float arithmetic is exact in nanoseconds.
    now=st.integers(1_700_000_000, 2_000_000_000),
    age_ns=st.integers(0, 2 * WINDOW_NS),
)
@example(
    now=1_780_000_000, age_ns=1_780_000_000 * SECOND_NS
)  # a fresh DB's cursor of 0
def test_the_first_query_fits_loki_and_keeps_a_cursor_inside_the_window(now, age_ns):
    now_ns = now * SECOND_NS
    stored = now_ns - age_ns
    cursor = stats_lib.initial_cursor(stored, False, float(now), BACKFILL_DAYS)
    assert now_ns - cursor <= LOKI_MAX_QUERY_NS
    assert cursor == max(stored, now_ns - WINDOW_NS)
