"""`trend.skip_list` over generated weekly sweep histories.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest evals/tests/test_trend_properties.py
"""

import os
import sys

from hypothesis import given
from hypothesis import strategies as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trend import FULL_RUN_EVERY_S, RUNS_KEY, record_run, skip_list

WEEK = 7 * 86400
CASES = ("a/1", "a/2", "b/1")
EPOCHS = ("e1", "e2", "unknown")

_case = st.sampled_from(["PASS", "FAIL", "SKIPPED", None])
_sweep = st.tuples(
    st.sampled_from(EPOCHS), st.fixed_dictionaries({c: _case for c in CASES})
)


def _row(cid: str, status: str) -> dict:
    met = None if status == "SKIPPED" else status == "PASS"
    healthy = 0 if status == "SKIPPED" else 3
    return {
        "id": cid,
        "status": status,
        "thresholdMet": met,
        "healthy": healthy,
        "passes": 3 if met else 0,
        "passRate": 1.0 if met else 0.0,
        "costUsd": 0,
    }


def _history(sweeps: list[tuple[str, dict]]) -> dict:
    hist: dict = {}
    for week, (epoch, cases) in enumerate(sweeps):
        report = [_row(cid, s) for cid, s in cases.items() if s is not None]
        record_run(hist, report, ts=week * WEEK, mode="hermetic", epoch=epoch)
    return hist


@given(
    st.lists(_sweep, min_size=1, max_size=8),
    st.sampled_from(EPOCHS),
    st.integers(0, 6 * WEEK),
    st.sets(st.sampled_from(CASES)),
)
def test_every_skipped_case_is_stable_in_the_epoch_and_the_sweep_is_not_due_a_full_run(
    sweeps, epoch, after, on_disk
):
    hist = _history(sweeps)
    last = hist[RUNS_KEY][-1]
    now = last["ts"] + after
    skipped = skip_list(hist, epoch=epoch, now=now, case_ids=on_disk)
    if not skipped:
        return
    assert epoch != "unknown" and last["epoch"] == epoch
    full = [r["ts"] for r in hist[RUNS_KEY] if r["skipped"] == 0]
    assert full and now - max(full) < FULL_RUN_EVERY_S
    for cid in skipped:
        assert cid in on_disk
        assert any(e["ts"] == last["ts"] for e in hist[cid])
        signal = [
            e["thresholdMet"]
            for e in hist[cid]
            if e["epoch"] == epoch and e["thresholdMet"] is not None
        ]
        assert signal[-3:] == [True, True, True]
