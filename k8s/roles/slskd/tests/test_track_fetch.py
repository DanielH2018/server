"""The track-fetch sidecar: a stuck album's tracks, searched one at a time and imported one by one.

The cycle tests pass `track_fetch.cycle` a fake `request` that answers like Lidarr and slskd
and records every write.

Run: uv run pytest k8s/roles/slskd/tests/test_track_fetch.py
"""

import json
import urllib.error
from collections.abc import Callable
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

import track_fetch as tf

NOW = 1_800_000_000.0
DAY = tf.DAY


def _track(
    title="テレフォン・ナンバー", duration=270.0, artist="Various Artists"
) -> tf.Track:
    return tf.Track(1, title, duration, 10, 100, 5, artist)


def _response(*files: dict, user="peer", free=True, speed=1000) -> dict:
    return {
        "username": user,
        "hasFreeUploadSlot": free,
        "uploadSpeed": speed,
        "files": list(files),
    }


def _file(
    name="05. テレフォン・ナンバー.mp3",
    length: int | None = 271,
    bitrate=320,
    size=9000,
) -> dict:
    return {
        "filename": "Music\\Junko Ohashi\\Magical\\" + name,
        "size": size,
        "length": length,
        "bitRate": bitrate,
        "extension": name.rsplit(".", 1)[-1],
    }


def test_a_file_named_for_the_track_with_its_length_is_chosen():
    found = tf.choose_file(_track(), [_response(_file())])
    assert found is not None and found.username == "peer"


@pytest.mark.parametrize(
    "file",
    [
        _file(length=300),
        _file(length=None),
        _file(name="05. Other Song.mp3"),
        _file(bitrate=128),
        _file(name="05. テレフォン・ナンバー.m4a"),
    ],
    ids=["length off", "no length", "other title", "low bitrate", "other format"],
)
def test_a_file_that_misses_any_check_is_refused(file):
    assert tf.choose_file(_track(), [_response(file)]) is None


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Look Down", "Schönberg_Les Misérables_01_Look Down.flac"),
        ("Gorgeous", "03. Gorgeous [feat. Kid Cudi].mp3"),
        ("Opening / Main Titles", "01 Opening - Main Titles.mp3"),
        (
            "Burning for Your Love",
            "12-ace_warrior_-_burning_for_your_love-zzzz_int.mp3",
        ),
        (
            "Gas Gas Gas (instrumental version)",
            "3. GAS GAS GAS (INSTRUMENTAL VERSION).flac",
        ),
        ("Yofo", "Molotov - Yofo (Album Version Explicit).mp3"),
        ("1986年のマリリン", "本田美奈子 - Golden☆Best - 05 - 1986年のマリリン.mp3"),
    ],
)
def test_a_file_whose_name_carries_the_whole_title_qualifies(title, name):
    track = _track(title=title)
    assert tf.choose_file(track, [_response(_file(name=name))]) is not None


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("ONE", "01 - Precious One 〜かけがえのないストーリー.mp3"),
        (
            "I Will Survive (1981 re‐recording)",
            "Gloria Gaynor - 01 - I Will Survive.mp3",
        ),
        (
            "ラブ・ミー・テンダー",
            "04. ラブ・ミー・テンダー (Treasure Voice Version).flac",
        ),
    ],
    ids=[
        "inside a longer title",
        "re-recording missing",
        "another version",
    ],
)
def test_a_file_named_for_another_song_or_version_is_refused(title, name):
    track = _track(title=title)
    assert tf.choose_file(track, [_response(_file(name=name))]) is None


def test_a_file_from_a_live_or_covers_album_is_refused_for_a_studio_track():
    for folder in ("Minako Honda (1986) (live) Budokan", "雨宮天｜COVERS II"):
        live = _file()
        live["filename"] = "Music\\%s\\05. テレフォン・ナンバー.mp3" % folder
        assert tf.choose_file(_track(), [_response(live)]) is None


def test_mp3_beats_flac_then_a_free_slot_beats_a_queue():
    flac = _response(_file(name="05. テレフォン・ナンバー.flac"), user="flac")
    queued = _response(_file(), user="queued", free=False, speed=9999)
    free = _response(_file(), user="free", speed=10)
    found = tf.choose_file(_track(), [flac, queued, free])
    assert found is not None and found.username == "free"


def test_a_compilation_track_is_searched_by_title_and_others_by_artist_and_title():
    assert _track(title="Fantasy (Remastered)").query() == "Fantasy"
    assert (
        _track(artist="Iyo Matsumoto").query() == "Iyo Matsumoto テレフォン・ナンバー"
    )


def _album(n: int) -> tf.Album:
    return tf.Album(n, 5, "Various Artists", n * 100)


def test_an_album_first_seen_later_waits_out_the_stuck_days():
    state = tf.State()
    assert tf.stuck_albums([_album(3)], state, NOW, first_run=False) == []
    later = NOW + tf.STUCK_DAYS * DAY
    stuck = tf.stuck_albums([_album(3)], state, later, first_run=False)
    assert [a.id for a in stuck] == [3]


def test_a_track_that_finds_nothing_waits_twice_as_long_each_time_up_to_the_cap():
    state = tf.State()
    waits = []
    for _ in range(8):
        tf.back_off(1, state, NOW)
        waits.append(state.tries["1"][1] - NOW)
    assert waits[:2] == [tf.RETRY_HOURS * 3600, 2 * tf.RETRY_HOURS * 3600]
    assert waits[-1] == tf.MAX_RETRY_DAYS * DAY


class _Apps:
    """Answers like Lidarr and slskd.

    Album n monitors release n*100 unless `releases` names another. Release r has tracks
    r//10+1..r//10+3, titled and recorded as Song n*10+1..n*10+3 for its album n, and without
    files unless their id is in `has_file`. `tracks` replaces a release's tracks.
    """

    def __init__(
        self,
        albums: list[int],
        files: set[str] | None = None,
        tags: dict | None = None,
        releases: dict[int, int] | None = None,
        tracks: dict[int, list[dict]] | None = None,
    ):
        self.albums = albums
        self.files = files or set()
        self.tags = tags or {}
        self.releases = releases or {}
        self.tracks = tracks or {}
        self.has_file: set[int] = set()
        self.searches: list[str] = []
        self.writes: list[tuple[str, Any]] = []

    def release(self, album: int) -> int:
        return self.releases.get(album, album * 100)

    def __call__(
        self, url, method="GET", headers=None, data: dict | None = None, timeout=None
    ):
        path = url.split("//", 1)[1].split("/", 1)[1]
        if path.startswith("api/v1/wanted/missing"):
            records = [
                {
                    "id": n,
                    "artistId": 5,
                    "artist": {"artistName": "Various Artists"},
                    "releases": [{"id": self.release(n), "monitored": True}],
                }
                for n in self.albums
            ]
            return {"totalRecords": len(records), "records": records}
        if path.startswith("api/v1/album/"):
            n = int(path.rsplit("/", 1)[1])
            return {"id": n, "releases": [{"id": self.release(n), "monitored": True}]}
        if path.startswith("api/v1/track"):
            release = int(path.rsplit("=", 1)[1])
            if release in self.tracks:
                return self.tracks[release]
            n = release // 100
            return [
                {
                    "id": release // 10 + i,
                    "title": f"Song {n * 10 + i}",
                    "duration": 200000,
                    "hasFile": release // 10 + i in self.has_file,
                    "foreignRecordingId": f"rec-{n * 10 + i}",
                }
                for i in (1, 2, 3)
            ]
        if path == "api/v0/searches" and method == "POST":
            self.searches.append((data or {})["searchText"])
            return {"id": "s%d" % len(self.searches)}
        if path.startswith("api/v0/searches/") and path.endswith("/responses"):
            text = self.searches[-1]
            return (
                [_response(_file(name=f"{text}.mp3", length=200))]
                if text in self.files
                else []
            )
        if path.startswith("api/v0/searches/"):
            return {"isComplete": True}
        if path.startswith("api/v1/manualimport"):
            return [
                {"path": p, "quality": {"quality": {"name": "MP3-320"}}, "tracks": t}
                for p, t in self.tags.items()
            ]
        self.writes.append((path, data))
        return None


def _lidarr(wanted: tf.Track, tags: dict | None = None) -> _Apps:
    """Lidarr with `wanted` file-less on its album's monitored release, and no albums missing."""
    row = {
        "id": wanted.id,
        "title": wanted.title,
        "duration": 270000,
        "hasFile": False,
        "foreignRecordingId": wanted.recording_id,
    }
    return _Apps(
        albums=[],
        tags=tags,
        releases={wanted.album_id: wanted.release_id},
        tracks={wanted.release_id: [row]},
    )


@pytest.fixture
def env(tmp_path):
    def make(request, *, dry_run):
        return tf.Env(request, tmp_path, dry_run, lambda _seconds: None)

    return make


ALBUMS = list(range(1, tf.SEARCHES_PER_CYCLE + 3))


def test_a_cycle_searches_one_track_per_album_up_to_its_budget(env):
    apps = _Apps(albums=ALBUMS)
    summary = tf.cycle(env(apps, dry_run=True), tf.State(), NOW, first_run=True)
    assert apps.searches == ["Song %d1" % a for a in ALBUMS][: tf.SEARCHES_PER_CYCLE]
    assert summary.startswith(
        "track-fetch: %d stuck albums, %d searched"
        % (len(ALBUMS), tf.SEARCHES_PER_CYCLE)
    )


def test_the_next_cycle_starts_with_the_albums_that_waited_longest(env):
    apps = _Apps(albums=ALBUMS)
    state = tf.State()
    tf.cycle(env(apps, dry_run=True), state, NOW, first_run=True)
    tf.cycle(env(apps, dry_run=True), state, NOW + 600, first_run=False)
    first_unsearched = ALBUMS[tf.SEARCHES_PER_CYCLE]
    assert apps.searches[tf.SEARCHES_PER_CYCLE] == "Song %d1" % first_unsearched


def test_a_dry_run_downloads_and_imports_nothing(env):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps = _Apps(albums=[1], files={"Song 11"})
    state = tf.State()
    tf.cycle(env(apps, dry_run=True), state, NOW, first_run=True)
    assert apps.writes == [] and state.pending == []


def test_a_match_is_downloaded_then_imported_onto_its_track_once_it_arrives(
    env, tmp_path
):
    apps = _Apps(albums=[1], files={"Song 11"})
    state = tf.State()
    tf.cycle(env(apps, dry_run=False), state, NOW, first_run=True)
    ((download, body),) = apps.writes
    assert download == "api/v0/transfers/downloads/peer"
    (pending,) = state.pending
    arrived = tmp_path / "Magical" / "Song 11.mp3"
    assert pending.path == str(arrived)
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * body[0]["size"])
    apps.tags = {str(arrived): [{"id": 11, "title": "Song 11"}]}
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    command = next(data for path, data in apps.writes if path == "api/v1/command")
    assert command["name"] == "ManualImport"
    assert command["files"][0]["trackIds"] == [11]
    assert command["files"][0]["albumReleaseId"] == 100
    assert state.pending == []


def test_a_file_whose_tags_name_another_song_is_deleted_not_imported(env, tmp_path):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    arrived = tmp_path / "Magical" / "Song 11.mp3"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = _track(title="Song 11")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    apps = _lidarr(wanted, {str(arrived): [{"id": 99, "title": "Another Song"}]})
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    assert not arrived.exists()
    assert [path for path, _ in apps.writes] == []


def test_a_file_whose_tags_name_another_version_is_deleted_not_imported(env, tmp_path):
    arrived = tmp_path / "Eurobeat" / "Gas Gas Gas.mp3"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = _track(title="Gas Gas Gas (a cappella)")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    apps = _lidarr(wanted, {str(arrived): [{"id": 99, "title": "Gas Gas Gas"}]})
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    assert not arrived.exists()
    assert apps.writes == []


def test_a_file_whose_tags_differ_only_by_an_accent_is_imported(env, tmp_path):
    arrived = tmp_path / "Les Mis" / "11 ABC Cafe _ Red And Black.flac"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = _track(title="ABC Cafe / Red and Black")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    apps = _lidarr(
        wanted, {str(arrived): [{"id": 99, "title": "ABC Café / Red and Black"}]}
    )
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    ((path, command),) = apps.writes
    assert path == "api/v1/command" and command["files"][0]["trackIds"] == [1]


def test_a_file_whose_tags_match_no_track_is_imported(env, tmp_path):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    arrived = tmp_path / "FUNTIME" / "05 Secret Lovers.mp3"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = _track(title="Secret Lovers")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    apps = _lidarr(wanted, {str(arrived): []})
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    ((path, command),) = apps.writes
    assert path == "api/v1/command" and command["files"][0]["trackIds"] == [1]


def test_a_file_lidarr_does_not_list_is_deleted_not_imported(env, tmp_path):
    arrived = tmp_path / "FUNTIME" / "05 Secret Lovers.mp3"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = _track(title="Secret Lovers")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    apps = _lidarr(wanted)
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    assert not arrived.exists() and apps.writes == []


def test_a_file_whose_tags_name_the_same_recording_in_another_script_is_imported(
    env, tmp_path
):
    arrived = tmp_path / "Reflections" / "CD1-03. 寺尾聰 - ルビーの指環.mp3"
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * 9000)
    wanted = tf.Track(1, "ルビーの指環", 270.0, 10, 100, 5, "寺尾聰", "rec-ruby")
    state = tf.State(pending=[tf.Pending(wanted, str(arrived), 9000, NOW)])
    tags = [{"id": 99, "title": "Ruby No Yubiwa", "foreignRecordingId": "rec-ruby"}]
    apps = _lidarr(wanted, {str(arrived): tags})
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    ((path, command),) = apps.writes
    assert path == "api/v1/command" and command["files"][0]["trackIds"] == [1]


def _two_arrived(tmp_path) -> tuple[_Apps, tf.State, list[Path]]:
    """Lidarr with albums 1 and 2, and an arrived file pending for the first track of each."""
    apps = _Apps(albums=[])
    state = tf.State()
    files = []
    for n in (1, 2):
        track = tf.Track(n * 10 + 1, f"Song {n}1", 200.0, n, n * 100, 5, "Artist")
        path = tmp_path / f"Song {n}1.mp3"
        path.write_bytes(b"x")
        state.pending.append(tf.Pending(track, str(path), 1, NOW))
        apps.tags[str(path)] = []
        files.append(path)
    return apps, state, files


def _failing(apps: _Apps, part: str, error: Callable[[str], Exception]):
    """`apps`, but a call whose URL ends with `part` raises `error(url)`."""

    def request(url, **kw):
        if url.endswith(part):
            raise error(url)
        return apps(url, **kw)

    return request


def _http(code: int) -> Callable[[str], Exception]:
    return lambda url: urllib.error.HTTPError(
        url, code, "refused", Message(), BytesIO()
    )


def _imported(apps: _Apps) -> list[int]:
    return [
        data["files"][0]["trackIds"][0]
        for path, data in apps.writes
        if path == "api/v1/command"
    ]


def test_a_file_whose_album_is_gone_is_dropped_in_place_and_the_next_is_imported(
    env, tmp_path
):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps, state, (gone, _) = _two_arrived(tmp_path)
    request = _failing(apps, "api/v1/album/1", _http(404))
    tf.cycle(env(request, dry_run=False), state, NOW + 600, first_run=False)
    assert state.pending == []
    assert gone.exists()
    assert not tf.due(11, state, NOW + 1200)
    assert _imported(apps) == [21]


@pytest.mark.parametrize(
    ("part", "error"),
    [
        ("api/v1/album/1", _http(500)),
        ("api/v1/album/1", _http(409)),
        ("track?albumReleaseId=100", _http(404)),
        ("api/v1/album/1", lambda _url: TimeoutError("timed out")),
    ],
    ids=[
        "the album read fails",
        "Lidarr answers slskd's 409",
        "another read answers 404",
        "a read times out",
    ],
)
def test_a_file_lidarr_fails_on_stays_pending_and_the_next_is_imported(
    env, tmp_path, part, error
):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps, state, (kept, _) = _two_arrived(tmp_path)
    request = _failing(apps, part, error)
    tf.cycle(env(request, dry_run=False), state, NOW + 30 * DAY, first_run=False)
    assert [p.track.id for p in state.pending] == [11]
    assert kept.exists()
    assert _imported(apps) == [21]


def test_an_unreachable_lidarr_ends_the_cycle_and_keeps_every_file_pending(
    env, tmp_path
):
    apps, state, _ = _two_arrived(tmp_path)
    request = _failing(
        apps, "api/v1/album/1", lambda _url: urllib.error.URLError("refused")
    )
    with pytest.raises(urllib.error.URLError):
        tf.cycle(env(request, dry_run=False), state, NOW + 600, first_run=False)
    assert [p.track.id for p in state.pending] == [11, 21]


def test_a_drop_is_logged_although_the_missing_albums_read_then_fails(
    env, tmp_path, capsys
):
    apps, state, _ = _two_arrived(tmp_path)

    def request(url, **kw):
        if url.endswith("api/v1/album/1"):
            raise _http(404)(url)
        if "wanted/missing" in url:
            raise _http(500)(url)
        return apps(url, **kw)

    with pytest.raises(urllib.error.HTTPError) as raised:
        tf.cycle(env(request, dry_run=False), state, NOW + 600, first_run=False)
    raised.value.close()
    assert capsys.readouterr().out.count("dropped Song 11.mp3") == 1


def _arrive(env, tmp_path, apps: _Apps, state: tf.State) -> Path:
    """Runs the cycle that enqueues album 1's first track, then lands its file."""
    tf.cycle(env(apps, dry_run=False), state, NOW, first_run=True)
    (pending,) = state.pending
    arrived = Path(pending.path)
    arrived.parent.mkdir()
    arrived.write_bytes(b"x" * pending.size)
    apps.tags = {str(arrived): [{"id": 11, "title": "Song 11"}]}
    return arrived


def test_a_file_for_an_album_moved_to_another_release_is_imported_onto_that_release(
    env, tmp_path
):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps = _Apps(albums=[1], files={"Song 11"})
    state = tf.State()
    _arrive(env, tmp_path, apps, state)
    apps.releases = {1: 150}
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    (command,) = [data for path, data in apps.writes if path == "api/v1/command"]
    assert command["files"][0]["albumReleaseId"] == 150
    assert command["files"][0]["trackIds"] == [16]
    assert not tf.due(16, state, NOW + 1200)


@pytest.mark.parametrize(
    "change", ["the track has a file", "the new release lacks the song"]
)
def test_a_file_whose_track_is_gone_by_import_is_deleted_not_imported(
    env, tmp_path, change
):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps = _Apps(albums=[1], files={"Song 11"})
    state = tf.State()
    arrived = _arrive(env, tmp_path, apps, state)
    if change == "the track has a file":
        apps.has_file = {11}
    else:
        apps.releases = {1: 150}
        apps.tracks = {150: []}
    tf.cycle(env(apps, dry_run=False), state, NOW + 600, first_run=False)
    assert not arrived.exists()
    assert [path for path, _ in apps.writes if path == "api/v1/command"] == []
    assert state.pending == []


def test_a_pending_download_saved_without_a_recording_id_still_loads(tmp_path):
    saved = tmp_path / "track-fetch.json"
    track = {
        "id": 1,
        "title": "Song 11",
        "duration_s": 200.0,
        "album_id": 1,
        "release_id": 100,
        "artist_id": 5,
        "artist": "Various Artists",
    }
    saved.write_text(
        '{"pending": [{"track": %s, "path": "x.mp3", "size": 1, "enqueued": 0}]}'
        % json.dumps(track)
    )
    state = tf.load_state(saved)
    assert state is not None and state.pending[0].track.recording_id == ""


def test_a_download_slskd_refuses_backs_off_its_track_and_the_cycle_goes_on(env):
    apps = _Apps(albums=[1, 2], files={"Song 11", "Song 21"})

    def offline_peer(url, **kw):
        if url.endswith("transfers/downloads/peer") and kw["data"][0][
            "filename"
        ].endswith("Song 11.mp3"):
            raise urllib.error.HTTPError(
                url, 500, "Internal Server Error", Message(), BytesIO()
            )
        return apps(url, **kw)

    state = tf.State()
    summary = tf.cycle(env(offline_peer, dry_run=False), state, NOW, first_run=True)
    assert [p.track.id for p in state.pending] == [21]
    assert not tf.due(11, state, NOW + 600)
    assert summary.endswith("2 searched, 2 matched, 1 in flight")


@pytest.mark.parametrize("part", ["api/v0/searches", "transfers/downloads/peer"])
def test_a_409_from_slskd_ends_the_cycle_and_backs_off_no_track(env, part):
    request = _failing(_Apps(albums=[1], files={"Song 11"}), part, _http(409))
    state = tf.State()
    with pytest.raises(tf.Disconnected):
        tf.cycle(env(request, dry_run=False), state, NOW, first_run=True)
    assert tf.due(11, state, NOW)


@pytest.mark.parametrize(
    "error",
    [_http(404), lambda _url: TimeoutError("timed out")],
    ids=["404", "timeout"],
)
def test_an_album_whose_tracks_cannot_be_read_takes_the_last_turn(env, error):
    # fact: k8s/roles/slskd/CLAUDE.md#Autonomous-role contract for track-fetch
    apps = _Apps(albums=ALBUMS)
    request = _failing(apps, "track?albumReleaseId=100", error)
    state = tf.State()
    tf.cycle(env(request, dry_run=True), state, NOW, first_run=True)
    others = ["Song %d1" % a for a in ALBUMS[1:]]
    assert apps.searches == others[: tf.SEARCHES_PER_CYCLE - 1]
    tf.cycle(env(request, dry_run=True), state, NOW + 600, first_run=False)
    assert apps.searches[: len(others)] == others
