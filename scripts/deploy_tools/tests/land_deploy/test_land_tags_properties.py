"""Properties of `land_tags.rotation_note` over generated stale-key maps.

The note is "" exactly when every stale key is an added key no file reads, and it names every
other stale key. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.land_tags import rotation_note

_name = st.from_regex(r"[a-z][a-z0-9_]{0,15}", fullmatch=True)
_stale = st.dictionaries(_name, st.text("abc ;", min_size=1, max_size=20), max_size=6)


@given(_stale, st.sets(_name, max_size=6))
def test_the_note_is_empty_exactly_when_only_unread_additions_are_stale(stale, unread):
    assert (rotation_note(stale, unread) == "") == (set(stale) <= unread)


@given(_stale, st.sets(_name, max_size=6))
def test_the_note_names_every_owed_key_and_no_unread_addition(stale, unread):
    note = rotation_note(stale, unread)
    for name in stale:
        assert (f"`{name}`:" in note) == (name not in unread)
