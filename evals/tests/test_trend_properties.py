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

# Weighted toward PASS and e1, so a three-run streak inside one epoch is a common draw.
_case = st.sampled_from(["PASS", "PASS", "PASS", "FAIL", "SKIPPED", None])
_sweep = st.tuples(
    st.sampled_from(["e1", "e1", "e1", "e2", "unknown"]),
    st.fixed_dictionaries({c: _case for c in CASES}),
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


def _expected(hist: dict, epoch: str, now: int, on_disk: set[str]) -> list[str]:
    """The skip list worked out from the rules, without trend's helpers."""
    runs = hist[RUNS_KEY]
    last = runs[-1]
    full = [r["ts"] for r in runs if r["skipped"] == 0]
    if epoch == "unknown" or last["epoch"] != epoch:
        return []
    if not full or now - max(full) >= FULL_RUN_EVERY_S:
        return []
    out = []
    for cid in sorted(on_disk):
        entries = hist.get(cid, [])
        if not any(e["ts"] == last["ts"] for e in entries):
            continue
        signal = [
            e["thresholdMet"]
            for e in entries
            if e["epoch"] == epoch and e["thresholdMet"] is not None
        ]
        if len(signal) >= 3 and all(signal[-3:]):
            out.append(cid)
    return out


@given(
    st.lists(_sweep, min_size=1, max_size=8),
    st.sampled_from(EPOCHS),
    st.integers(0, 6 * WEEK),
    st.sets(st.sampled_from(CASES)),
)
def test_the_skip_list_is_the_cases_stable_in_the_epoch_unless_a_full_run_is_due(
    sweeps, epoch, after, on_disk
):
    hist = _history(sweeps)
    now = hist[RUNS_KEY][-1]["ts"] + after
    assert skip_list(hist, epoch=epoch, now=now, case_ids=on_disk) == _expected(
        hist, epoch, now, on_disk
    )
