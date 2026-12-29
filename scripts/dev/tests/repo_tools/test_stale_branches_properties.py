"""`stale_branches.py`: which branches are reported, and whose issue is the Dependency Dashboard.

A branch is held by name, or by a claim on an issue its batch name carries. A look-alike
dashboard from another account holds nothing. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/repo_tools/test_stale_branches_properties.py
"""

from lib.fanout_branch import batch_issues
from dev.stale_branches import (
    DASHBOARD_TITLE,
    IDLE_DAYS,
    Branch,
    dashboard_branches,
    stale,
)
from hypothesis import assume, given
from hypothesis import strategies as st

_RENOVATE_LOGINS = ("app/renovate", "renovate[bot]")

# Logins built around Renovate's spellings, where a substring match admits an impostor.
_lookalikes = st.builds(
    lambda prefix, name, suffix: f"{prefix}{name}{suffix}",
    st.text(max_size=6),
    st.sampled_from(("renovate", *_RENOVATE_LOGINS)),
    st.text(max_size=6),
)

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
        and b.name not in held
        and not claimed & set(batch_issues(b.name))
        and NOW - b.tip_time >= IDLE_DAYS * DAY
    }


@given(login=_lookalikes | st.text(max_size=20))
def test_only_renovates_own_logins_author_the_dashboard(login):
    assume(login not in _RENOVATE_LOGINS)
    issue = {"title": DASHBOARD_TITLE, "body": "fake", "author": {"login": login}}
    assert dashboard_branches([issue]) is None
