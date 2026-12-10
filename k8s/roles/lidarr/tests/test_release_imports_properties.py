"""Properties of `release_imports`, which pairs a listed album's unmapped files with its tracks.

Files and tracks draw recordings and titles from small shared pools, so files tagged as a
sibling edition, songs the library already holds, repeated titles and files of other albums
all occur together.

Run: uv run pytest k8s/roles/lidarr/tests/test_release_imports_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

import seed_lidarr_quality_profiles as seed

ALBUM = 7
RECORDINGS = [f"rec-{n}" for n in range(8)]
TITLES = [seed.title_key(t) for t in ("One", "Two", "Three", "Four")]

tracks_strategy = st.lists(
    st.builds(
        seed.ReleaseTrack,
        id=st.integers(1, 1000),
        recording=st.sampled_from(RECORDINGS),
        title=st.sampled_from(TITLES),
        has_file=st.booleans(),
    ),
    max_size=8,
    unique_by=lambda t: t.id,
)
files_strategy = st.lists(
    st.builds(
        seed.FolderFile,
        path=st.integers(0, 50).map(lambda n: f"/data/media/music/a/{n:02}.flac"),
        album_id=st.sampled_from([ALBUM, ALBUM + 1, None]),
        recording=st.sampled_from([*RECORDINGS, None]),
        title=st.sampled_from([*TITLES, ""]),
        quality=st.just({"quality": {"id": 6, "name": "FLAC"}}),
        indexer_flags=st.just(0),
    ),
    max_size=10,
    unique_by=lambda f: f.path,
)


@given(files_strategy, tracks_strategy)
def test_every_import_fills_an_empty_track_of_the_release_once(files, tracks) -> None:
    pairs = seed.release_imports(ALBUM, files, tracks)
    empty = {t.id for t in tracks if not t.has_file}
    track_ids = [track_id for _, track_id in pairs]
    assert set(track_ids) <= empty
    assert len(track_ids) == len(set(track_ids))
    assert len({f.path for f, _ in pairs}) == len(pairs)


@given(files_strategy, tracks_strategy)
def test_only_a_file_lidarr_matched_to_the_album_is_imported(files, tracks) -> None:
    assert all(
        f.album_id == ALBUM for f, _ in seed.release_imports(ALBUM, files, tracks)
    )


@given(files_strategy, tracks_strategy)
def test_a_file_pairs_by_its_recording_or_else_by_a_title_off_the_release(
    files, tracks
) -> None:
    by_id = {t.id: t for t in tracks}
    recordings = {t.recording for t in tracks}
    for file, track_id in seed.release_imports(ALBUM, files, tracks):
        track = by_id[track_id]
        assert file.recording == track.recording or (
            file.recording not in recordings and file.title == track.title != ""
        )
