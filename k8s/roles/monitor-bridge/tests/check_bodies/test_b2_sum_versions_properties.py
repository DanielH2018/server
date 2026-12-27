"""`b2_sum_versions` sums a listing whose every version has a length, and refuses any other."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from verdicts.storage import b2_sum_versions

SIZES = st.integers(min_value=0, max_value=10**12)
LENGTH_FIELDS = st.sampled_from(["contentLength", "size"])
VERSIONS = st.lists(st.tuples(LENGTH_FIELDS, SIZES), max_size=8)
NO_LENGTH = st.sampled_from([{}, {"contentLength": None}, {"size": None}])


def _files(versions):
    return [{field: size} for field, size in versions]


@given(pages=st.lists(VERSIONS, max_size=4))
def test_every_length_is_summed_an_explicit_zero_included(pages):
    sizes = [size for page in pages for _, size in page]
    listing = [{"files": _files(page)} for page in pages]
    assert b2_sum_versions(listing) == (sum(sizes), len(sizes))


@given(before=VERSIONS, bad=NO_LENGTH, after=VERSIONS)
def test_a_version_with_no_length_anywhere_is_refused(before, bad, after):
    files = [*_files(before), bad, *_files(after)]
    with pytest.raises(ValueError, match="no length"):
        b2_sum_versions([{"files": files}])
