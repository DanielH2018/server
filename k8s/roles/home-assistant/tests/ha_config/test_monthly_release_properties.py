"""Properties of `same_monthly_release`: only the year and the month of a version decide it.

Run: uv run pytest k8s/roles/home-assistant/tests/ha_config/test_monthly_release_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from test_configuration_lists_default_config import same_monthly_release

_MONTHS = st.tuples(st.integers(2020, 2099), st.integers(1, 12))
_PATCHES = st.integers(0, 40)


def _version(month: tuple[int, int], patch: int) -> str:
    return f"{month[0]}.{month[1]}.{patch}"


@given(month=_MONTHS, recorded=_PATCHES, pinned=_PATCHES)
def test_a_bug_fix_release_needs_no_new_read(month, recorded, pinned):
    assert same_monthly_release(_version(month, pinned), _version(month, recorded))


@given(months=st.lists(_MONTHS, min_size=2, max_size=2, unique=True), patch=_PATCHES)
def test_a_release_of_another_month_needs_a_new_read(months, patch):
    recorded, pinned = months
    assert not same_monthly_release(_version(pinned, patch), _version(recorded, patch))
