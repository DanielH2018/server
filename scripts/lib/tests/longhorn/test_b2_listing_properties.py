"""`B2Session.list_files` returns every page's files, and refuses a page it cannot read."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lib.b2 import B2Error, B2Session

AUTH = {
    "apiInfo": {
        "storageApi": {
            "apiUrl": "https://api.example",
            "allowed": {"buckets": [{"id": "bid", "name": "bucket"}]},
        }
    },
    "authorizationToken": "tok",
}
GOOD_PAGES = st.lists(
    st.lists(st.text(max_size=4).map(lambda name: {"fileName": name}), max_size=3).map(
        lambda files: {"files": files}
    ),
    max_size=3,
)
NO_FILES = st.sampled_from(
    [{}, {"files": None}, {"files": {}}, {"fileNames": [{"fileName": "a"}]}]
)


def _list(pages, versions):
    """List `pages` in order, each but the last carrying a cursor to the next."""
    chained = [{**page, "nextFileName": "next"} for page in pages[:-1]] + pages[-1:]
    replies = iter([AUTH, *chained])
    session = B2Session("k", "s", transport=lambda *_args: next(replies))
    return session.list_files("p/", versions=versions)


@given(before=GOOD_PAGES, bad=NO_FILES, after=GOOD_PAGES, versions=st.booleans())
def test_a_page_with_no_files_list_anywhere_is_refused_and_an_empty_one_is_not(
    before, bad, after, versions
):
    good = [*before, {"files": []}, *after]
    assert _list(good, versions) == [f for page in good for f in page["files"]]
    with pytest.raises(B2Error, match="no files list"):
        _list([*before, bad, *after], versions)
