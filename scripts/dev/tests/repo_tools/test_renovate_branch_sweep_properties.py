"""`renovate_branch_sweep.py:dashboard_body` admits a Dependency Dashboard only from Renovate.

The author check is exact: a login that merely contains "renovate" is another account. The
property test runs under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/repo_tools/test_renovate_branch_sweep_properties.py
"""

import pytest
from dev.renovate_branch_sweep import DASHBOARD_TITLE, NoDashboard, dashboard_body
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


@given(login=_lookalikes | st.text(max_size=20))
def test_only_renovates_own_logins_author_the_dashboard(login):
    assume(login not in _RENOVATE_LOGINS)
    issue = {"title": DASHBOARD_TITLE, "body": "fake", "author": {"login": login}}
    with pytest.raises(NoDashboard):
        dashboard_body([issue])
