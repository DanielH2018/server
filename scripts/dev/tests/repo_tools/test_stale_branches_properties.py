"""`stale_branches.py:stale` reports exactly the unheld, idle branches outside Renovate and the default.

A branch is held by name, or by a claim on an issue its batch name carries. The property test
runs under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/repo_tools/test_stale_branches_properties.py
"""

from dev.fanout_lib.target import batch_issues
from dev.stale_branches import IDLE_DAYS, Branch, stale
from hypothesis import given
from hypothesis import strategies as st

DAY = 86400
NOW = 1000 * DAY

_names = st.sampled_from(
    (
        "master",
        "renovate/a",
        "renovate/b",
        "worktree-fanout-1",
        "worktree-fanout-2-3",
        "worktree-agent+fanout-3",
        "claude/x",
        "worktree-y",
    )
)
_branches = st.lists(
    st.builds(Branch, _names, st.integers(NOW - 30 * DAY, NOW)),
    unique_by=lambda b: b.name,
)


@given(branches=_branches, held=st.sets(_names), claimed=st.sets(st.integers(1, 4)))
def test_stale_reports_exactly_the_unheld_idle_branches(branches, held, claimed):
    reported = {s.name for s in stale(branches, "master", held, claimed, NOW)}

    assert reported == {
        b.name
        for b in branches
        if b.name != "master"
        and not b.name.startswith("renovate/")
        and b.name not in held
        and not claimed & set(batch_issues(b.name))
        and NOW - b.tip_time >= IDLE_DAYS * DAY
    }
