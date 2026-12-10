"""Properties of track-fetch's title match and import target (`track_titles.title_key`,
`track_titles.filename_titles`, `track_fetch.current_track`, `track_fetch.tags_agree`).

Titles and the words around them are drawn from letters, so a title is always a whole run of
words and never borrows a separator.

Run: uv run pytest k8s/roles/slskd/tests/test_track_fetch_properties.py
"""

import unicodedata

from hypothesis import example, given
from hypothesis import strategies as st

import track_fetch as tf
import track_titles as titles

WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyzアイウエオ", min_size=1, max_size=8)
TITLE = st.lists(WORD, min_size=1, max_size=4).map(" ".join)


@given(title=TITLE, before=WORD)
@example(title="honey", before="milk n")
def test_a_title_inside_a_longer_title_is_not_carried(title, before):
    name = "02 - %s %s.mp3" % (before, title)
    assert titles.title_key(title) not in titles.filename_titles(name)


@given(
    title=TITLE,
    version=st.sampled_from(["live", "remix", "instrumental", "a cappella"]),
)
def test_a_version_the_file_lacks_is_not_carried(title, version):
    wanted = "%s (%s)" % (title, version)
    assert titles.title_key(wanted) not in titles.filename_titles("01 - %s.mp3" % title)


ACCENTED = st.text(alphabet="aeiouncAEIOUNC", min_size=1, max_size=12)
ACCENT = st.sampled_from(["\u0301", "\u0300", "\u0308", "\u0303"])


@given(title=ACCENTED, accent=ACCENT)
@example(title="ABC Cafe", accent="\u0301")
def test_a_latin_accent_does_not_change_a_title(title, accent):
    accented = unicodedata.normalize("NFC", "".join(c + accent for c in title))
    assert titles.title_key(accented) == titles.title_key(title)


@given(
    kana=st.sampled_from("かきくけこさしすせそたちつてとはひふへほカキクケコハヒフヘホ")
)
def test_a_kana_voicing_mark_still_changes_a_title(kana):
    voiced = unicodedata.normalize("NFC", kana + "\u3099")
    assert titles.title_key(voiced) != titles.title_key(kana)


def _on(release: int, track_id: int, title: str, recording: str = "") -> tf.Track:
    return tf.Track(track_id, title, 200.0, 1, release, 5, "Various Artists", recording)


IDS = st.integers(min_value=1, max_value=6)


@given(
    old_id=IDS,
    old_title=TITLE,
    old_release=st.sampled_from([100, 150]),
    new_release=st.sampled_from([100, 150]),
    new_tracks=st.lists(st.tuples(IDS, TITLE), max_size=5),
)
def test_an_import_lands_on_a_file_less_track_of_the_monitored_release(
    old_id, old_title, old_release, new_release, new_tracks
):
    old = _on(old_release, old_id, old_title)
    file_less = [_on(new_release, i, t) for i, t in new_tracks]
    found = tf.current_track(old, file_less)
    moved = old_release != new_release
    same = [
        t
        for t in file_less
        if (
            titles.title_key(t.title) == titles.title_key(old.title)
            if moved
            else t.id == old.id
        )
    ]
    assert found == (same[0] if same else None)
    assert found is None or found.release_id == new_release


@given(wanted=TITLE, tagged=TITLE, recording=WORD, other=WORD)
@example(wanted="ルビーの指環", tagged="ruby no yubiwa", recording="r", other="s")
def test_a_tag_match_on_the_same_recording_agrees_whatever_its_title(
    wanted, tagged, recording, other
):
    track = _on(100, 1, wanted, recording)
    assert tf.tags_agree([tf.TagMatch(99, tagged, recording)], track)
    if other != recording and titles.title_key(tagged) != titles.title_key(wanted):
        assert not tf.tags_agree([tf.TagMatch(99, tagged, other)], track)


@given(wanted=TITLE, tagged=TITLE)
def test_a_missing_recording_id_never_makes_two_titles_agree(wanted, tagged):
    track = _on(100, 1, wanted)
    agree = tf.tags_agree([tf.TagMatch(99, tagged, "")], track)
    assert agree == (titles.title_key(tagged) == titles.title_key(wanted))
