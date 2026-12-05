"""Properties of track-fetch's filename title match (`track_fetch.filename_titles`).

Titles and the words around them are drawn from letters, so a title is always a whole run of
words and never borrows a separator.

Run: uv run pytest k8s/roles/slskd/tests/test_track_fetch_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

import track_fetch as tf

WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyzアイウエオ", min_size=1, max_size=8)
TITLE = st.lists(WORD, min_size=1, max_size=4).map(" ".join)


@given(title=TITLE, before=WORD)
@example(title="honey", before="milk n")
def test_a_title_inside_a_longer_title_is_not_carried(title, before):
    name = "02 - %s %s.mp3" % (before, title)
    assert tf.title_key(title) not in tf.filename_titles(name)


@given(
    title=TITLE,
    version=st.sampled_from(["live", "remix", "instrumental", "a cappella"]),
)
def test_a_version_the_file_lacks_is_not_carried(title, version):
    wanted = "%s (%s)" % (title, version)
    assert tf.title_key(wanted) not in tf.filename_titles("01 - %s.mp3" % title)
