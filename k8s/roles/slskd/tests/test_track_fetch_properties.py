"""Properties of track-fetch's title match (`track_fetch.title_key`, `track_fetch.filename_titles`).

Titles and the words around them are drawn from letters, so a title is always a whole run of
words and never borrows a separator.

Run: uv run pytest k8s/roles/slskd/tests/test_track_fetch_properties.py
"""

import unicodedata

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


ACCENTED = st.text(alphabet="aeiouncAEIOUNC", min_size=1, max_size=12)
ACCENT = st.sampled_from(["\u0301", "\u0300", "\u0308", "\u0303"])


@given(title=ACCENTED, accent=ACCENT)
@example(title="ABC Cafe", accent="\u0301")
def test_a_latin_accent_does_not_change_a_title(title, accent):
    accented = unicodedata.normalize("NFC", "".join(c + accent for c in title))
    assert tf.title_key(accented) == tf.title_key(title)


@given(
    kana=st.sampled_from("かきくけこさしすせそたちつてとはひふへほカキクケコハヒフヘホ")
)
def test_a_kana_voicing_mark_still_changes_a_title(kana):
    voiced = unicodedata.normalize("NFC", kana + "\u3099")
    assert tf.title_key(voiced) != tf.title_key(kana)
