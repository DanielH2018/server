"""Properties of the Lidarr failed-import actuator's grouping of a download's albums
(`lidarr_imports.failed_imports`, `lidarr_imports.album_files`).

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_imports_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

import lidarr_imports as imports

# Download number -> how many albums it holds.
DOWNLOADS = st.dictionaries(st.integers(1, 50), st.integers(1, 5), max_size=5)
# The track count of each album in one download of several albums.
ALBUM_SIZES = st.lists(st.integers(1, 12), min_size=2, max_size=5)


def _record(queue_id: int, download: int, album: int) -> dict:
    return {
        "id": queue_id,
        "downloadId": f"{download:040X}",
        "albumId": album,
        "title": f"Download {download}",
        "trackedDownloadState": "importFailed",
        "statusMessages": [{"title": "", "messages": ["Has unmatched tracks"]}],
    }


@given(downloads=DOWNLOADS, data=st.data())
def test_a_download_is_one_item_naming_each_of_its_albums(downloads, data):
    pairs = [(d, 100 * d + n) for d, count in downloads.items() for n in range(count)]
    repeats = data.draw(st.lists(st.sampled_from(pairs), max_size=5)) if pairs else []
    order = data.draw(st.permutations(pairs + repeats))
    records = [_record(i, d, album) for i, (d, album) in enumerate(order)]
    found = imports.failed_imports({"totalRecords": len(records), "records": records})
    assert len({item.key for item in found}) == len(found) == len(downloads)
    assert sorted(
        (int(item.download_id, 16), album) for item in found for album in item.album_ids
    ) == sorted(pairs)


@given(sizes=ALBUM_SIZES, extra=st.integers(0, 6), data=st.data())
def test_every_complete_album_of_a_download_fits_whatever_matched_nothing(
    sizes, extra, data
):
    releases = {
        album: [
            imports.Track(100 * album + n, f"rec-{album}-{n}", f"song{album}x{n}")
            for n in range(size)
        ]
        for album, size in enumerate(sizes, start=1)
    }
    files = [
        imports.File(f"/{t.id}.mp3", {}, 0, t.recording, t.title, album)
        for album, tracks in releases.items()
        for t in tracks
    ]
    files += [
        imports.File(f"/extra{n}.mp3", {}, 0, None, "", None) for n in range(extra)
    ]
    files = data.draw(st.permutations(files))
    for album, tracks in releases.items():
        own = imports.album_files(files, album, tuple(releases))
        found = imports.fit(own, {album: tracks})
        assert found is not None
        assert (found.missing, found.stray) == (0, 0)
        assert {f.album_id for f, _ in found.tracks} == {album}
