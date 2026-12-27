"""`b2_sum_versions` sums a listing whose every page has files and every file a length."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from verdicts.storage import b2_sum_versions

SIZES = st.integers(min_value=0, max_value=10**12)
LENGTH_FIELDS = st.sampled_from(["contentLength", "size"])
ACTIONS = st.sampled_from(["upload", "hide", "start", "folder"])
VERSIONS = st.lists(st.tuples(LENGTH_FIELDS, SIZES, ACTIONS), max_size=8)
NO_LENGTH = st.sampled_from([{}, {"contentLength": None}, {"size": None}])
NO_FILES = st.sampled_from(
    [{}, {"files": None}, {"files": {}}, {"fileVersions": [{"contentLength": 9}]}]
)


def _files(versions):
    return [{field: size, "action": action} for field, size, action in versions]


@given(pages=st.lists(VERSIONS, max_size=4))
def test_every_length_is_summed_and_every_unfinished_upload_counted(pages):
    sizes = [size for page in pages for _, size, _ in page]
    actions = [action for page in pages for _, _, action in page]
    listing = [{"files": _files(page)} for page in pages]
    assert b2_sum_versions(listing) == (
        sum(sizes),
        len(sizes),
        actions.count("start"),
    )


@given(before=VERSIONS, bad=NO_LENGTH, after=VERSIONS)
def test_a_version_with_no_length_anywhere_is_refused(before, bad, after):
    files = [*_files(before), bad, *_files(after)]
    with pytest.raises(ValueError, match="no length"):
        b2_sum_versions([{"files": files}])


@given(before=VERSIONS, bad=NO_FILES, after=VERSIONS)
def test_a_page_with_no_files_list_anywhere_is_refused(before, bad, after):
    pages = [{"files": _files(before)}, bad, {"files": _files(after)}]
    with pytest.raises(RuntimeError, match="B2 listing files"):
        b2_sum_versions(pages)
