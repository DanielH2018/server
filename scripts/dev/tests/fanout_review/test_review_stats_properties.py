"""`review_stats.by_rung` over generated review records, resumed units among them.

Run: uv run pytest scripts/dev/tests/fanout_review/test_review_stats_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib.review_stats import by_rung, summarize

_RUNGS = st.one_of(
    st.none(),
    st.builds(
        lambda model, effort: {"model": model, "effort": effort, "budget_usd": 20},
        st.sampled_from(["sonnet", "opus", "fable"]),
        st.sampled_from(["medium", "high"]),
    ),
)
_RECORDS = st.lists(
    st.fixed_dictionaries(
        {
            "batch": st.sampled_from(["1", "2", "3"]),
            "implementer": _RUNGS,
            "resumed": st.booleans(),
            "outcome": st.sampled_from(["pr", "needs-input", "failed"]),
            "costs": st.dictionaries(
                st.sampled_from(["implement", "review", "conflict"]),
                st.integers(0, 1000).map(lambda cents: cents / 100),
            ),
            "fix_rounds": st.integers(0, 2),
            "verdict": st.sampled_from(
                ["", "none (exit 75)", "VERDICT: settled (PR #1)"]
            ),
        }
    ),
    max_size=12,
)


@given(_RECORDS)
def test_the_rungs_partition_the_batches_and_the_spend(rows):
    total = summarize(rows)
    rungs = by_rung(rows).values()
    assert sum(m["batches"] for m in rungs) == total["batches"]
    assert round(sum(m["spend"] for m in rungs), 2) == total["spend"]
    assert sum(m["fix_rounds"] for m in rungs) == total["fix_rounds"]
    for key in ("outcomes", "verdicts"):
        merged = {}
        for m in rungs:
            for name, count in m[key].items():
                merged[name] = merged.get(name, 0) + count
        assert merged == total[key]
