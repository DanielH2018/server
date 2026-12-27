"""`Version.parse` keeps every length B2 sent, 0 included, and refuses an entry with none."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backup.purge_hidden_versions import Version
from lib.b2 import B2Error

ENTRIES = st.fixed_dictionaries(
    {
        "fileName": st.text(max_size=8),
        "fileId": st.text(max_size=8),
        "action": st.sampled_from(["upload", "hide", "start"]),
    }
)
NO_LENGTH = st.dictionaries(st.sampled_from(["contentLength", "size"]), st.none())


@given(
    entry=ENTRIES,
    field=st.sampled_from(["contentLength", "size"]),
    size=st.integers(min_value=0, max_value=10**12),
    missing=NO_LENGTH,
)
def test_a_length_is_kept_and_its_absence_is_refused(entry, field, size, missing):
    assert Version.parse({**entry, **missing, field: size}).size == size
    with pytest.raises(B2Error, match="no length"):
        Version.parse({**entry, **missing})
