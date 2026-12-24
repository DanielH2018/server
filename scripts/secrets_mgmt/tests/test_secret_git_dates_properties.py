"""Which secrets git dates, and which registry rows trail git, over drawn histories and rows.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_git_dates_properties.py
"""

import datetime as dt

from hypothesis import given
from hypothesis import strategies as st

from _rotation_fakes import Fakes, build_tools
from secrets_mgmt.git_dates import (
    MERGE_GRACE,
    advance_last_rotated,
    ciphertext_rotation_dates,
    rows_left_behind,
)
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry

NAMES = st.sampled_from(["a_token", "b_password", "c_api_key", "d_webhook"])
# A narrow window, so gaps on both sides of the grace are common.
DAYS = st.dates(dt.date(2026, 1, 1), dt.date(2026, 4, 1))
RECORDED = st.dictionaries(NAMES, st.none() | DAYS)
IN_GIT = st.dictionaries(NAMES, DAYS)
# What each revision of `secrets.yml` holds, newest first.
REVISIONS = st.lists(
    st.dictionaries(NAMES, st.sampled_from(["ENC[1]", "ENC[2]"])),
    min_size=1,
    max_size=6,
)


def _registry(recorded) -> Registry:
    return Registry({name: Entry("assisted", day) for name, day in recorded.items()})


@given(recorded=RECORDED, in_git=IN_GIT)
def test_a_row_is_left_behind_exactly_when_git_is_past_the_grace(recorded, in_git):
    expected = [
        name
        for name, day in sorted(recorded.items())
        if day and name in in_git and in_git[name] > day + MERGE_GRACE
    ]
    assert rows_left_behind(_registry(recorded), in_git) == expected


@given(recorded=RECORDED, in_git=IN_GIT)
def test_an_advanced_row_holds_the_later_date_and_none_is_left_behind(recorded, in_git):
    reg = _registry(recorded)
    advance_last_rotated(reg, in_git)
    assert rows_left_behind(reg, in_git) == []
    for name, day in recorded.items():
        assert reg.entries[name].last_rotated == (
            day and max(day, in_git.get(name, day))
        )


@given(revisions=REVISIONS)
def test_only_a_secret_the_file_still_holds_takes_a_date_from_it(revisions):
    """A secret that moved to its own file changed no value, so its registry row keeps its date."""
    history = [
        (f"sha{age}", (dt.date(2026, 4, 1) - dt.timedelta(days=age)).isoformat(), held)
        for age, held in enumerate(revisions)
    ]
    tools, _calls = build_tools(Fakes(history=history))
    assert ciphertext_rotation_dates(tools).keys() == revisions[0].keys()
