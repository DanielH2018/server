"""Property tests for the two streak helpers that decide when a failing check pages.

`down_streak` is folded over a run of check results the way `checks/notify.py:check_discord`
folds it: an `ok` result resets the count to 0, a down result advances it.
`cached_success` is driven by a clock that only moves forward and a read that answers from a
drawn list of verdicts.
"""

from hypothesis import given
from hypothesis import strategies as st

from bridge.streaks import ProbeCache, cached_success, down_streak
from bridge.types import CheckResult

THRESHOLDS = st.integers(1, 10)
RESULTS = st.lists(st.booleans(), max_size=30)


@given(RESULTS, THRESHOLDS)
def test_a_check_pages_exactly_when_its_failure_run_reaches_the_threshold(
    results, threshold
):
    count = 0
    run = 0
    for up in results:
        if up:
            count = 0
            run = 0
            continue
        run += 1
        count, hold_ok, msg = down_streak(count, threshold, "boom", "grace")
        assert count == run
        assert hold_ok is (run < threshold)
        if hold_ok:
            assert msg == "down streak %d/%d (grace): boom" % (run, threshold)
        else:
            assert msg == "boom (%d cycles)" % run


@st.composite
def probe_cycles(draw) -> tuple[float, list[tuple[float, CheckResult]]]:
    """(interval_s, [(now, the verdict a read at that moment returns)]), `now` non-decreasing."""
    interval = draw(st.integers(1, 100))
    steps = draw(st.lists(st.integers(0, 2 * interval), max_size=20))
    verdicts = draw(
        st.lists(
            st.builds(CheckResult, st.booleans(), st.sampled_from(["a", "b"])),
            min_size=len(steps),
            max_size=len(steps),
        )
    )
    now = 1_000_000.0
    cycles = []
    for step, verdict in zip(steps, verdicts, strict=True):
        now += step
        cycles.append((now, verdict))
    return float(interval), cycles


@given(probe_cycles())
def test_only_a_success_younger_than_the_interval_skips_the_read(cycle_plan):
    interval, cycles = cycle_plan
    probe: ProbeCache = {"ts": None, "ok": True, "msg": ""}
    read_at: float | None = None
    last = CheckResult(False, "")
    for now, verdict in cycles:
        reads = []

        def read(verdict=verdict, reads=reads):
            reads.append(verdict)
            return verdict

        result = cached_success(probe, interval, now, read)
        if read_at is not None and last.ok and now - read_at < interval:
            assert reads == []
            assert result.ok
        else:
            assert reads == [verdict]
            assert result == verdict
            read_at, last = now, verdict
        assert (probe["ts"], probe["ok"], probe["msg"]) == (read_at, last.ok, last.msg)
