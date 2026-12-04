"""autofix-bridge's Lidarr backlog search: a few missing albums at a time, paced by Lidarr.

The cycle tests drive `autofix.run_backlog` against one local server that answers Lidarr's
`wanted/missing` and `queue`, and records each command POST it receives.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_backlog.py
"""

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

import autofix
import lidarr_backlog as backlog

NOW = 1_800_000_000
HOUR = 3600
INTERVAL = 6 * HOUR


def _album(n: int, hours_ago: float | None) -> dict:
    record = {"id": n, "title": f"Album {n}", "artist": {"artistName": f"Artist {n}"}}
    if hours_ago is not None:
        searched = datetime.fromtimestamp(NOW - hours_ago * HOUR, UTC)
        record["lastSearchTime"] = searched.strftime("%Y-%m-%dT%H:%M:%SZ")
    return record


def _page(records: list[dict]) -> dict:
    return {"totalRecords": len(records), "records": records}


def _choose(albums: list[dict], queued: frozenset[int] = frozenset(), batch: int = 2):
    return backlog.choose(
        backlog.parse_missing(_page(albums)), queued, NOW, INTERVAL, batch
    )


def test_never_searched_albums_go_first_then_the_least_recently_searched():
    chosen = _choose([_album(1, 10), _album(2, 30), _album(3, None)])
    assert [a.id for a in chosen.albums] == [3, 2]


def test_an_album_with_a_queue_record_is_skipped():
    chosen = _choose(
        [_album(1, 30), _album(2, 20), _album(3, 10)], queued=frozenset({1})
    )
    assert [a.id for a in chosen.albums] == [2, 3]


def test_an_album_searched_within_the_interval_holds_the_whole_batch():
    chosen = _choose([_album(1, None), _album(2, 30), _album(3, 1)])
    assert chosen.albums == []
    assert chosen.summary(NOW) == "backlog held: Artist 3 - Album 3 searched 1.0h ago"


def test_a_short_page_is_refused():
    with pytest.raises(ValueError, match="holds 2 records and returned 1"):
        backlog.parse_missing({"totalRecords": 2, "records": [_album(1, None)]})


class _Lidarr:
    """Answers like Lidarr's `wanted/missing`, `queue` and `command`, and keeps the commands."""

    def __init__(self, albums: list[dict], queued: list[int] | None = None):
        self.albums = albums
        self.queued = queued or []
        self.commands: list[dict] = []

    def answer(
        self, method: str, path: str, body: bytes, headers
    ) -> tuple[int, object]:
        if headers.get("X-Api-Key") != "lidarr-key":
            return 401, {}
        if method == "POST" and path == "/api/v1/command":
            self.commands.append(json.loads(body))
            return 201, {"id": len(self.commands)}
        if path == "/api/v1/wanted/missing":
            return 200, _page(self.albums)
        return 200, _page([{"id": 100 + n, "albumId": n} for n in self.queued])


class _Posts(list):
    def __call__(self, msg: str) -> bool:
        self.append(msg)
        return True


@pytest.fixture
def serve():
    """Serves a `_Lidarr` and returns a backlog actuator pointed at it, which records its posts."""
    servers = []

    def start(app: _Lidarr, dry_run: bool = False) -> autofix.BacklogActuator:
        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                length = int(self.headers.get("Content-Length") or 0)
                status, payload = app.answer(
                    self.command,
                    urlsplit(self.path).path,
                    self.rfile.read(length),
                    self.headers,
                )
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _reply

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return autofix.BacklogActuator(
            lidarr=(f"http://127.0.0.1:{server.server_port}", "lidarr-key"),
            interval=INTERVAL,
            batch=2,
            dry_run=dry_run,
            post=_Posts(),
        )

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_due_batch_is_one_album_search_command_and_one_report(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _Lidarr([_album(1, 30), _album(2, None), _album(3, 20)], queued=[3])
    actuator = serve(app)
    summary = autofix.run_backlog(autofix.CycleState(), NOW, actuator)
    assert app.commands == [{"name": "AlbumSearch", "albumIds": [2, 1]}]
    assert summary == "backlog 2 of 3 missing"
    assert actuator.post == [
        "Searched [Lidarr] 2 of 3 missing albums: Artist 2 - Album 2; Artist 1 - Album 1"
    ]


def test_the_process_waits_out_the_interval_even_when_lidarr_records_no_search(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    app = _Lidarr([_album(1, None), _album(2, None)])
    actuator = serve(app)
    state = autofix.CycleState()
    autofix.run_backlog(state, NOW, actuator)
    assert autofix.run_backlog(state, NOW + HOUR, actuator) == "backlog next in 300m"
    autofix.run_backlog(state, NOW + INTERVAL, actuator)
    assert len(app.commands) == 2


def test_a_dry_run_reports_the_batch_and_searches_nothing(serve):
    app = _Lidarr([_album(1, None)])
    actuator = serve(app, dry_run=True)
    autofix.run_backlog(autofix.CycleState(), NOW, actuator)
    assert app.commands == []
    assert actuator.post == [
        "WOULD search [Lidarr] 1 of 1 missing albums: Artist 1 - Album 1"
    ]


def test_the_cycle_runs_the_backlog_search_beside_sonarr_and_radarr(serve):
    actuator = serve(_Lidarr([_album(1, None)]))
    off = autofix.LidarrActuator(lidarr=("", ""), qbt=("", ""))
    assert autofix.run_once(autofix.CycleState(), off, actuator) == (
        True,
        "arr auto-block disabled (no API keys); backlog 1 of 1 missing",
    )


def test_a_zero_batch_turns_the_backlog_search_off():
    assert not autofix.BacklogActuator(lidarr=("http://x", "key"), batch=0).enabled
