"""`fanout.py board`'s `throttled` field over generated unit memory properties.

A running batch's row names it throttled exactly when its MemoryCurrent and MemoryHigh are
numbers, the current is above the high, and the full memory pressure is a number at or above
`THROTTLED_PRESSURE`. A throttled row names the memory and pressure it was judged on. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_batch_board_properties.py
"""

import dataclasses

from hypothesis import example, given
from hypothesis import strategies as st

from dev.fanout_lib.batch_board import board
from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.unit_state import GIB, THROTTLED_PRESSURE
from _fanout_fakes import fake_tools, ok

B = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "u1", [1], "t")

_BYTES = st.integers(0, 16 * GIB)
# What `systemctl show` prints: a byte count, `[not set]` without accounting, and `infinity`
# only for a limit. `awk` prints the pressure as a percentage, or nothing without PSI.
_CURRENT = st.one_of(_BYTES, st.just("[not set]"))
_HIGH = st.one_of(_BYTES, st.sampled_from(["infinity", "[not set]"]))
_PRESSURE = st.one_of(
    st.none(),
    st.floats(0, 100).map(lambda p: round(p, 2)),
    st.just(THROTTLED_PRESSURE),
    st.just(""),
)


def _row(current: int | str, high: int | str, pressure: float | str | None) -> dict:
    props = f"MemoryCurrent={current}\nMemoryHigh={high}\nMemoryMax={6 * GIB}\n"
    if pressure is not None:
        props += f"MemoryPressureFull={pressure}\n"
    tools, run = fake_tools()
    run.answers = {
        "daniel-box": ok(
            "--- board 1\nphase \nphase_since \n"
            "=== 1\nActiveState=active\nResult=success\nExecMainStatus=0\n"
            f"{props}--- stderr\n--- report\n"
        )
    }
    (row,) = board([B], tools)
    return dataclasses.asdict(row)


@given(current=_CURRENT, high=_HIGH, pressure=_PRESSURE)
@example(current=4 * GIB + 1, high=4 * GIB, pressure=THROTTLED_PRESSURE)
@example(current=4 * GIB, high=4 * GIB, pressure=100.0)
@example(current=5 * GIB, high="infinity", pressure=100.0)
def test_a_running_row_is_throttled_exactly_when_it_stalls_over_its_memory_high(
    current, high, pressure
):
    row = _row(current, high, pressure)
    judged = (
        isinstance(current, int)
        and isinstance(high, int)
        and isinstance(pressure, float)
        and current > high
        and pressure >= THROTTLED_PRESSURE
    )
    assert row["running"] is True
    assert bool(row["throttled"]) == judged
    if judged:
        assert (
            f"{current / GIB:.2f} GiB over its MemoryHigh of {high / GIB:.2f} GiB, "
            f"full memory pressure {pressure:.0f}%"
        ) in row["throttled"]
