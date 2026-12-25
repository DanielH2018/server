"""autofix-bridge's Lidarr failed-import actuator: import a download that fits a release, else blocklist.

The cycle tests drive `autofix.run_imports` against one local server that answers Lidarr's
`queue`, `history`, `album`, `manualimport` and `track`, and records each write it receives.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_imports.py
"""

import json
import threading
import urllib.error
from collections.abc import Callable, Collection
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest

import autofix
import lidarr_imports as imports


def _file(
    n: int,
    recording: str | None = None,
    title: str | None = None,
    album_id: int | None = None,
) -> imports.File:
    return imports.File(
        path=f"/data/torrents/Album/{n:02d}.mp3",
        quality={"quality": {"id": 4, "name": "MP3-320"}},
        indexer_flags=0,
        recording=recording if recording is not None else f"rec-{n}",
        title=imports.normalise(title if title is not None else f"Song {n}"),
        album_id=album_id,
    )


def _tracks(count: int, offset: int = 0) -> list[imports.Track]:
    return [
        imports.Track(100 + n, f"rec-{n}", imports.normalise(f"Song {n}"))
        for n in range(1 + offset, count + 1 + offset)
    ]


def test_a_stray_file_beside_a_complete_release_still_fits():
    files = [_file(n) for n in range(1, 14)] + [_file(99, recording="", title="")]
    found = imports.fit(files, {7: _tracks(13)})
    assert found is not None
    assert (found.release_id, len(found.tracks), found.missing, found.stray) == (
        7,
        13,
        0,
        1,
    )


def test_three_stray_files_fit_no_release():
    files = [_file(n) for n in range(1, 14)] + [_file(90 + n, "", "") for n in range(3)]
    assert imports.fit(files, {7: _tracks(13)}) is None


def test_one_missing_track_fits_a_long_release_but_not_a_short_one():
    assert imports.fit([_file(n) for n in range(1, 16)], {7: _tracks(16)}) is not None
    assert imports.fit([_file(n) for n in range(1, 6)], {7: _tracks(6)}) is None


def test_two_missing_tracks_fit_no_release():
    assert imports.fit([_file(n) for n in range(1, 15)], {7: _tracks(16)}) is None


def test_a_file_matched_to_another_releases_recording_is_paired_by_title():
    # Stoney's 18-track release gives "Deja Vu", "Feel" and "Congratulations" other recordings
    # than the 14-track release Lidarr matched the files to.
    files = [_file(n) for n in range(1, 17)]
    files += [
        _file(17, recording="other-rec-17", title="Deja Vu"),
        _file(18, recording="other-rec-18", title="Feel"),
    ]
    tracks = _tracks(16) + [
        imports.Track(117, "rec-17", imports.normalise("Deja Vu")),
        imports.Track(118, "rec-18", imports.normalise("Feel")),
    ]
    found = imports.fit(files, {9: tracks})
    assert found is not None
    assert (found.missing, found.stray) == (0, 0)
    assert dict((f.path, t) for f, t in found.tracks)[files[-1].path] == 118


def test_the_release_with_the_fewest_missing_tracks_wins():
    files = [_file(n) for n in range(1, 17)]
    found = imports.fit(files, {1: _tracks(17), 2: _tracks(16)})
    assert found is not None and found.release_id == 2


def _record(
    n: int, *messages: str, state: str = "importFailed", album: int | None = None
) -> dict:
    return {
        "id": n if album is None else 100 * n + album,
        "downloadId": f"{n:040X}",
        "albumId": n if album is None else album,
        "title": f"Artist - Album {n}",
        "trackedDownloadState": state,
        "statusMessages": [
            {"title": "One or more tracks expected in this release", "messages": []},
            {"title": "01.mp3", "messages": list(messages)},
        ],
    }


def _failed(*records: dict) -> list[int]:
    page = {"totalRecords": len(records), "records": list(records)}
    return [f.queue_id for f in imports.failed_imports(page)]


def test_a_match_failure_is_a_candidate():
    assert _failed(
        _record(1, "Album match is not close enough: 54.7 % vs 80 % [album]")
    ) == [1]


def test_a_failure_with_any_other_message_or_none_is_not_a_candidate():
    assert (
        _failed(_record(1, "Has missing tracks", "Access to the path is denied")) == []
    )
    assert _failed(_record(2)) == []
    assert _failed(_record(3, "Has missing tracks", state="importPending")) == []


def test_a_download_with_one_record_that_failed_otherwise_is_not_a_candidate():
    assert (
        _failed(
            _record(1, "Has unmatched tracks", album=1),
            _record(1, "Access to the path is denied", album=2),
        )
        == []
    )


class _Lidarr:
    """Answers like Lidarr for failed downloads, and keeps the writes.

    Album `n` has `tracks[n]` on release `n`, download `n` holds `files[n]`, and a track id in
    `held` already has a file in the library. A download in `imported` shows a
    trackFileImported event in its history.
    """

    def __init__(self, records: list[dict], files: dict, tracks: dict):
        self.records = records
        self.files = files
        self.tracks = tracks
        self.held: set[int] = set()
        self.imported: set[str] = set()
        self.commands: list[dict] = []
        self.deletes: list[tuple[dict, dict]] = []

    def answer(self, method, path, query, body, headers):
        if headers.get("X-Api-Key") != "lidarr-key":
            return 401, {}
        if method == "POST" and path == "/api/v1/command":
            self.commands.append(json.loads(body))
            return 201, {"id": 1}
        if method == "DELETE" and path == "/api/v1/queue/bulk":
            self.deletes.append((query, json.loads(body)))
            return 200, None
        if path == "/api/v1/queue":
            return 200, {"totalRecords": len(self.records), "records": self.records}
        if path == "/api/v1/history":
            download = query["downloadId"][0]
            events = (
                [{"eventType": "trackFileImported"}]
                if download in self.imported
                else []
            )
            return 200, {"totalRecords": len(events), "records": events}
        if path.startswith("/api/v1/album/"):
            n = int(path.rsplit("/", 1)[1])
            return 200, {
                "id": n,
                "artistId": 500 + n,
                "statistics": {
                    "trackFileCount": sum(t.id in self.held for t in self.tracks[n]),
                    "trackCount": len(self.tracks[n]),
                },
                "releases": [{"id": n, "trackCount": len(self.tracks[n])}],
            }
        if path == "/api/v1/manualimport":
            n = int(query["downloadId"][0], 16)
            return 200, [
                {
                    "path": f.path,
                    "quality": f.quality,
                    "indexerFlags": 0,
                    "album": f.album_id and {"id": f.album_id},
                    "tracks": [{"foreignRecordingId": f.recording, "title": f.title}]
                    if f.recording
                    else [],
                }
                for f in self.files[n]
            ]
        if path == "/api/v1/track":
            n = int(query["albumReleaseId"][0])
            return 200, [
                {
                    "id": t.id,
                    "foreignRecordingId": t.recording,
                    "title": t.title,
                    "hasFile": t.id in self.held,
                }
                for t in self.tracks[n]
            ]
        return 404, {}


class _Reports(list):
    def __call__(self, msg: str) -> None:
        self.append(msg)


@pytest.fixture
def serve():
    """Serves a `_Lidarr` and returns an imports actuator pointed at it, which records its reports."""
    servers = []

    def start(
        app: _Lidarr, dry_run: bool = False, request: imports.Request = autofix._request
    ) -> autofix.ImportsActuator:
        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                status, payload = app.answer(
                    self.command,
                    url.path,
                    parse_qs(url.query),
                    self.rfile.read(length),
                    self.headers,
                )
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = _reply

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return autofix.ImportsActuator(
            lidarr=(f"http://127.0.0.1:{server.server_port}", "lidarr-key"),
            dry_run=dry_run,
            report=_Reports(),
            request=request,
        )

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _one_album(n: int = 1) -> _Lidarr:
    return _Lidarr(
        [_record(n, "Has unmatched tracks")],
        files={n: [_file(i) for i in range(1, 11)]},
        tracks={n: _tracks(10)},
    )


def _cycles(actuator, state, n: int) -> list[str]:
    return [autofix.run_imports(state, actuator)[1] for _ in range(n)]


def test_a_download_that_fits_is_imported_onto_its_release_once_grace_is_met(serve):
    app = _one_album()
    actuator = serve(app)
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES - 1)
    assert app.commands == []
    (summary,) = _cycles(actuator, state, 1)
    assert summary == "imports 1 failed, 1 import, 0 blocklist, 0 dismiss"
    (command,) = app.commands
    assert (
        command["name"],
        command["importMode"],
        command["replaceExistingFiles"],
    ) == (
        "ManualImport",
        "auto",
        False,
    )
    first = command["files"][0]
    assert {
        k: first[k] for k in ("artistId", "albumId", "albumReleaseId", "trackIds")
    } == {
        "artistId": 501,
        "albumId": 1,
        "albumReleaseId": 1,
        "trackIds": [101],
    }
    assert first["disableReleaseSwitching"] is True
    assert app.deletes == []
    assert actuator.report == [
        "Imported [Lidarr] Artist - Album 1 — 10 of 10 tracks on release 1 (3/3)"
    ]


def test_an_import_that_still_shows_failed_is_dismissed_once_history_shows_it_imported(
    serve,
):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _one_album()
    actuator = serve(app)
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES)
    app.imported.add(app.records[0]["downloadId"])
    _cycles(actuator, state, autofix.GRACE_CYCLES)
    ((query, body),) = app.deletes
    assert query == {
        "removeFromClient": ["false"],
        "blocklist": ["false"],
        "skipRedownload": ["true"],
    }
    assert body == {"ids": [1]}
    assert len(app.commands) == 1


def test_a_download_for_a_complete_album_is_blocklisted_not_imported(serve):
    app = _one_album()
    app.held = {t.id for t in app.tracks[1]}
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    assert app.commands == []
    ((query, _),) = app.deletes
    assert query["blocklist"] == ["true"]


def test_a_download_for_a_partial_album_imports_only_the_tracks_it_lacks(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _one_album()
    app.held = {101, 102, 103}
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    (command,) = app.commands
    assert sorted(f["trackIds"][0] for f in command["files"]) == list(range(104, 111))
    assert app.deletes == []


def test_a_download_that_fits_no_release_is_blocklisted(serve):
    app = _one_album()
    app.files[1] = app.files[1][:5]
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    assert app.commands == []
    ((query, _),) = app.deletes
    assert query["blocklist"] == ["true"]
    assert "no release fits its 5 matched files" in actuator.report[0]


def test_a_failure_that_is_not_a_match_failure_is_left_alone(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _one_album()
    app.records = [_record(1, "Access to the path is denied")]
    actuator = serve(app)
    summaries = _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES + 1)
    assert summaries[-1] == "imports 0 failed, 0 import, 0 blocklist, 0 dismiss"
    assert (app.commands, app.deletes) == ([], [])


def test_a_dry_run_reports_and_changes_nothing(serve):
    app = _one_album()
    actuator = serve(app, dry_run=True)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    assert (app.commands, app.deletes) == ([], [])
    assert actuator.report[0].startswith("WOULD import [Lidarr] Artist - Album 1")


def _two_albums(extra: int = 0) -> _Lidarr:
    """One download of the 10-track albums 1 and 2, plus `extra` files that match nothing."""
    files = [_file(n, album_id=1) for n in range(1, 11)]
    files += [_file(n, album_id=2) for n in range(11, 21)]
    files += [_file(90 + n, recording="", title="") for n in range(extra)]
    return _Lidarr(
        [_record(1, "Has unmatched tracks", album=n) for n in (1, 2)],
        files={1: files},
        tracks={1: _tracks(10), 2: _tracks(10, offset=10)},
    )


def _placed(command: dict) -> list[tuple[int, int, int, int]]:
    """Each file of a command as (artist, album, release, track)."""
    return [
        (f["artistId"], f["albumId"], f["albumReleaseId"], *f["trackIds"])
        for f in command["files"]
    ]


@pytest.mark.parametrize("extra", [0, 3])
def test_a_download_of_two_albums_is_imported_by_one_command(serve, extra):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _two_albums(extra)
    actuator = serve(app)
    summaries = _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    (command,) = app.commands
    assert _placed(command) == [(501, 1, 1, 100 + n) for n in range(1, 11)] + [
        (502, 2, 2, 100 + n) for n in range(11, 21)
    ]
    assert app.deletes == []
    assert summaries[-1] == "imports 1 failed, 1 import, 0 blocklist, 0 dismiss"
    assert actuator.report == [
        "Imported [Lidarr] Artist - Album 1 — 10 of 10 tracks on release 1; "
        "10 of 10 tracks on release 2 (3/3)"
    ]


def test_an_album_of_the_download_that_fits_nothing_is_named_and_the_other_imported(
    serve,
):
    app = _two_albums()
    del app.files[1][15:]
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    (command,) = app.commands
    assert {f["albumId"] for f in command["files"]} == {1}
    assert app.deletes == []
    assert (
        "— no release fits album 2; 10 of 10 tracks on release 1" in actuator.report[0]
    )


def test_a_download_whose_complete_album_is_left_out_imports_the_other(serve):
    app = _two_albums()
    app.held = {t.id for t in app.tracks[1]}
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    (command,) = app.commands
    assert {f["albumId"] for f in command["files"]} == {2}


def test_a_download_none_of_whose_albums_fits_is_blocklisted_once(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _two_albums()
    app.files[1] = app.files[1][:5] + app.files[1][10:15]
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    assert app.commands == []
    ((query, body),) = app.deletes
    assert query["blocklist"] == ["true"]
    assert body == {"ids": [101]}


def test_a_file_two_albums_could_claim_is_imported_onto_one(serve):
    app = _two_albums()
    app.files[1][9] = _file(10, recording="elsewhere", title="Intro", album_id=9)
    del app.files[1][19]
    for album in (1, 2):
        last = app.tracks[album].pop()
        app.tracks[album].append(imports.Track(last.id, last.recording, "intro"))
    actuator = serve(app)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    (command,) = app.commands
    paths = [f["path"] for f in command["files"]]
    assert len(paths) == len(set(paths)) == 19


def _albums(count: int) -> _Lidarr:
    """Downloads 1 to `count`, each of one 10-track album that fits its release."""
    return _Lidarr(
        [_record(n, "Has unmatched tracks") for n in range(1, count + 1)],
        files={n: [_file(i) for i in range(1, 11)] for n in range(1, count + 1)},
        tracks={n: _tracks(10) for n in range(1, count + 1)},
    )


def _failing(
    part: str, downloads: Collection[int], error: Callable[[], Exception]
) -> imports.Request:
    """`autofix._request`, raising `error()` for a call to `part` that names one of `downloads`."""

    def request(url, data=None, **kw):
        call = f"{url} {json.dumps(data)}"
        if part in url and any(f"{n:040X}" in call for n in downloads):
            raise error()
        return autofix._request(url, data=data, **kw)

    return request


def _http_500() -> Exception:
    return urllib.error.HTTPError("", 500, "refused", Message(), BytesIO())


def _imported(app: _Lidarr) -> list[int]:
    return [command["files"][0]["albumId"] for command in app.commands]


@pytest.mark.parametrize(
    ("part", "error"),
    [
        ("api/v1/history", _http_500),
        ("api/v1/manualimport", lambda: TimeoutError("timed out")),
        ("api/v1/command", _http_500),
    ],
    ids=["a read fails", "a read times out", "the import fails"],
)
def test_an_item_lidarr_fails_on_is_reported_and_the_next_is_imported(
    serve, part, error
):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _albums(2)
    actuator = serve(app, request=_failing(part, range(1, 2), error))
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES - 1)
    ok, summary = autofix.run_imports(state, actuator)
    assert not ok
    assert "Artist - Album 1: " in summary
    assert _imported(app) == [2]
    assert app.deletes == []
    (line,) = actuator.report
    assert "Artist - Album 2" in line
    # The failed item keeps its grace, so the next cycle tries it again.
    ok, summary = autofix.run_imports(state, actuator)
    assert not ok and "Artist - Album 1: " in summary


def test_items_that_keep_timing_out_fill_one_cycle_and_then_let_the_next_through(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    cap = autofix.MAX_ACTIONS_PER_CYCLE
    app = _albums(cap + 1)
    timing_out = _failing(
        "api/v1/manualimport", range(1, cap + 1), lambda: TimeoutError("timed out")
    )
    actuator = serve(app, request=timing_out)
    state = autofix.CycleState()
    *_, full = _cycles(actuator, state, autofix.GRACE_CYCLES)
    assert full.count("timed out") == cap
    assert _imported(app) == []
    (after,) = _cycles(actuator, state, 1)
    assert after.count("timed out") == cap - 1
    assert _imported(app) == [cap + 1]


def test_a_recovered_item_gets_its_turn_among_newer_items_that_keep_failing(serve):
    cap = autofix.MAX_ACTIONS_PER_CYCLE
    app = _albums(cap + 1)
    failing = set(range(1, cap + 2))
    actuator = serve(app, request=_failing("api/v1/history", failing, _http_500))
    state = autofix.CycleState()
    newer = app.records[1:]
    del app.records[1:]
    _cycles(actuator, state, 5 * autofix.GRACE_CYCLES)
    app.records += newer
    _cycles(actuator, state, autofix.GRACE_CYCLES)
    failing.remove(1)
    _cycles(actuator, state, 2)
    assert _imported(app) == [1]
