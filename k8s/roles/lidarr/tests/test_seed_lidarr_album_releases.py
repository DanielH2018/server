"""The seed Job's album releases: each listed album comes to track only its declared release.

Run: uv run pytest k8s/roles/lidarr/tests/test_seed_lidarr_album_releases.py
"""

import pytest

import seed_lidarr_quality_profiles as seed
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES

DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / "lidarr/defaults/main.yml").read_text()),
    "lidarr defaults/main.yml",
)
ALBUM_RELEASES: list[dict] = DEFAULTS["lidarr_album_releases"]


def _artist_path(artist_id: int) -> str:
    return f"/data/media/music/Artist {artist_id}"


def _album(album_id: int, spec: dict) -> dict:
    """A library album tracking a deluxe edition, with the declared release unmonitored.

    Its artist is `album_id + 100`, and the declared release's id is `album_id * 10 + 2`.
    """
    return {
        "id": album_id,
        "artistId": album_id + 100,
        "title": spec["title"],
        "foreignAlbumId": spec["album"],
        "monitored": True,
        "releases": [
            {
                "id": album_id * 10 + 1,
                "foreignReleaseId": f"deluxe-{album_id}",
                "monitored": True,
            },
            {
                "id": album_id * 10 + 2,
                "foreignReleaseId": spec["release"],
                "monitored": False,
            },
        ],
    }


def test_an_album_comes_to_track_only_its_declared_release() -> None:
    # fact: k8s/roles/lidarr/CLAUDE.md#The seed Job owns the quality and release profiles, and Lidarr has no Opus tier by the operator's ruling
    spec = ALBUM_RELEASES[0]
    body = seed.declared_album(_album(7, spec), spec["release"])
    monitored = [r["foreignReleaseId"] for r in body["releases"] if r["monitored"]]
    assert monitored == [spec["release"]]
    assert body["monitored"] is True


def test_a_release_the_album_does_not_carry_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="carries no release"):
        seed.declared_album(_album(7, ALBUM_RELEASES[0]), "not-a-release")


def _file(path: str, album_id: int | None, recording: str | None, title: str) -> dict:
    """A manual-import row as Lidarr answers it for one file in an artist folder."""
    return {
        "path": path,
        "album": None if album_id is None else {"id": album_id},
        "tracks": []
        if recording is None
        else [{"foreignRecordingId": recording, "title": title}],
        "quality": {"quality": {"id": 6, "name": "FLAC"}},
        "indexerFlags": 0,
    }


def _track(track_id: int, recording: str, title: str, has_file: bool = False) -> dict:
    return {
        "id": track_id,
        "foreignRecordingId": recording,
        "title": title,
        "hasFile": has_file,
    }


def _imports(rows: list[dict], tracks: list[dict], album_id: int = 7) -> dict[str, int]:
    files = seed.parse_folder_files(rows, {r["path"] for r in rows})
    pairs = seed.release_imports(album_id, files, seed.parse_release_tracks(tracks))
    return {f.path: track_id for f, track_id in pairs}


def test_a_file_tagged_as_a_sibling_edition_imports_onto_the_declared_track_of_its_title() -> (
    None
):
    rows = [
        _file("/m/a/01.flac", 7, "rec-1", "Jailbird"),
        _file("/m/a/02.flac", 7, "rec-std-2", "Hip Albatross!"),
    ]
    tracks = [
        _track(101, "rec-1", "Jailbird"),
        _track(102, "rec-digital-2", "Hip Albatross"),
    ]
    assert _imports(rows, tracks) == {"/m/a/01.flac": 101, "/m/a/02.flac": 102}


def test_a_track_that_already_has_a_file_takes_no_import() -> None:
    # fact: k8s/roles/lidarr/CLAUDE.md#The seed Job owns the quality and release profiles, and Lidarr has no Opus tier by the operator's ruling
    rows = [
        _file("/m/a/01.mp3", 7, "rec-1", "Kaze"),
        _file("/m/a/02.mp3", 7, "rec-2", "Kaze"),
    ]
    tracks = [_track(101, "rec-1", "Kaze", has_file=True), _track(102, "rec-3", "Kaze")]
    assert _imports(rows, tracks) == {"/m/a/02.mp3": 102}


def test_a_file_matched_to_another_album_or_to_no_track_stays_unmapped() -> None:
    rows = [
        _file("/m/a/01.flac", 8, "rec-1", "Monster"),
        _file("/m/a/02.flac", 7, None, ""),
        _file("/m/a/03.flac", None, "rec-2", "Runaway"),
    ]
    tracks = [_track(101, "rec-1", "Monster"), _track(102, "rec-2", "Runaway")]
    assert _imports(rows, tracks) == {}


def test_only_files_lidarr_lists_unmapped_and_matches_to_one_album_are_read() -> None:
    rows = [
        _file("/m/a/01.flac", 7, "rec-1", "One"),
        _file("/m/a/02.flac", 7, "rec-2", "Two"),
        _file("/m/a/03.flac", 7, "rec-3", "Three"),
        _file("/m/a/03.flac", 9, "rec-9", "Three"),
    ]
    files = seed.parse_folder_files(rows, {"/m/a/01.flac", "/m/a/03.flac"})
    assert [f.path for f in files] == ["/m/a/01.flac"]


def test_only_a_rescan_lidarr_has_not_finished_holds_the_import() -> None:
    assert seed.rescan_unfinished([{"name": "RescanFolders", "status": "queued"}])
    assert not seed.rescan_unfinished(
        [
            {"name": "RescanFolders", "status": "completed"},
            {"name": "RefreshArtist", "status": "started"},
        ]
    )
