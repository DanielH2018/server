"""autofix-bridge's Lidarr actuator: it removes only torrents that ran for hours with no data.

The cycle tests drive `autofix.run_lidarr` against one local server that answers qBittorrent's
`transfer/info` and `torrents/info` and Lidarr's `queue` and `queue/bulk`, and records each
DELETE it receives.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_lidarr_stalls.py
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

import autofix
import lidarr_stalls as stalls

NOW = 1_800_000_000
HOUR = 3600


def _torrent(n: int, **over) -> dict:
    row = {
        "hash": f"{n:040x}",
        "name": f"Album {n}",
        "state": "stalledDL",
        "progress": 0.5,
        "time_active": 3 * HOUR,
        "last_activity": NOW - 2 * HOUR,
    }
    return {**row, **over}


def _dead(row: dict) -> bool:
    return stalls.is_dead(stalls.parse_torrents([row])[0], NOW)


def test_a_stalled_torrent_that_ran_for_hours_with_no_data_is_dead():
    assert _dead(_torrent(1))
    assert _dead(_torrent(1, state="metaDL", progress=0, last_activity=NOW - 9 * HOUR))


def test_a_torrent_that_just_left_the_queue_is_not_dead():
    # Grabbed nine hours ago, queued until a minute ago: only its running time counts.
    assert not _dead(
        _torrent(1, state="metaDL", time_active=60, last_activity=NOW - 9 * HOUR)
    )


def test_a_torrent_that_received_data_recently_is_not_dead():
    assert not _dead(_torrent(1, last_activity=NOW - 600))


def test_a_downloading_torrent_is_not_dead():
    assert not _dead(_torrent(1, state="downloading"))


def test_the_dead_are_ordered_longest_idle_first_and_the_untracked_counted():
    rows = [_torrent(n, last_activity=NOW - (2 + n) * HOUR) for n in range(3)]
    rows.append(_torrent(99))
    ids = {r["hash"]: n for n, r in enumerate(rows) if r["name"] != "Album 99"}
    found = stalls.judge(stalls.parse_torrents(rows), ids, NOW)
    assert [r.torrent.name for r in found.dead] == ["Album 2", "Album 1", "Album 0"]
    assert (found.untracked, found.checked) == (1, 4)


def test_a_short_queue_page_is_refused():
    page = {"totalRecords": 2, "records": [{"id": 1, "downloadId": "AB"}]}
    with pytest.raises(ValueError, match="holds 2 records"):
        stalls.queue_ids(page)


@pytest.mark.parametrize("read", [stalls.parse_torrents, stalls.queue_ids])
def test_an_empty_answer_is_refused(read):
    with pytest.raises(ValueError, match="answered no"):
        read(None)


class _Apps:
    """Answers like qBittorrent and Lidarr on one port, and keeps the DELETEs it receives.

    A queue record's id is its torrent's hash read as a number, and a DELETE drops the
    torrents it names, as Lidarr's `removeFromClient` does.
    """

    def __init__(self, torrents: list[dict], dht_nodes: int = 300):
        self.torrents = torrents
        self.dht_nodes = dht_nodes
        self.deletes: list[tuple[dict, dict]] = []

    def answer(
        self, method: str, path: str, query: dict, body: bytes, headers
    ) -> tuple[int, object]:
        if path.startswith("/api/v2/"):
            if headers.get("Authorization") != "Bearer qbt-key":
                return 403, "Forbidden"
            if path == "/api/v2/transfer/info":
                return 200, {"dht_nodes": self.dht_nodes}
            return 200, [
                t for t in self.torrents if query.get("category") == ["lidarr"]
            ]
        if headers.get("X-Api-Key") != "lidarr-key":
            return 401, {}
        if method == "DELETE" and path == "/api/v1/queue/bulk":
            ids = json.loads(body)["ids"]
            self.deletes.append((query, {"ids": ids}))
            self.torrents = [t for t in self.torrents if int(t["hash"], 16) not in ids]
            return 200, None
        records = [
            {"id": int(t["hash"], 16), "downloadId": t["hash"].upper()}
            for t in self.torrents
        ]
        return 200, {"totalRecords": len(records), "records": records}

    def removed(self) -> list[int]:
        return [i for _, body in self.deletes for i in body["ids"]]


class _Posts(list):
    def __call__(self, msg: str) -> bool:
        self.append(msg)
        return True


@pytest.fixture
def serve():
    """Serves an `_Apps` and returns a live actuator pointed at it, which records its posts."""
    servers = []

    def start(apps: _Apps, dry_run: bool = False) -> autofix.LidarrActuator:
        class Handler(BaseHTTPRequestHandler):
            def _reply(self):
                url = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                status, payload = apps.answer(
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

            do_GET = do_DELETE = _reply

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        url = f"http://127.0.0.1:{server.server_port}"
        return autofix.LidarrActuator(
            lidarr=(url, "lidarr-key"),
            qbt=(url, "qbt-key"),
            dry_run=dry_run,
            post=_Posts(),
        )

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _cycles(
    actuator: autofix.LidarrActuator, state: autofix.CycleState, n: int
) -> list[str]:
    return [autofix.run_lidarr(state, NOW, actuator) for _ in range(n)]


def test_a_dead_torrent_is_removed_with_blocklist_and_research_once_grace_is_met(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    apps = _Apps([_torrent(1), _torrent(2, last_activity=NOW - 60)])
    actuator = serve(apps)
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES - 1)
    assert apps.deletes == []
    assert _cycles(actuator, state, 1)[0].endswith("removed 1")
    ((query, body),) = apps.deletes
    assert body == {"ids": [1]}
    assert query == {
        "removeFromClient": ["true"],
        "blocklist": ["true"],
        "skipRedownload": ["false"],
    }
    assert actuator.post == [
        "Blocklisted + re-searched [Lidarr] Album 1 — "
        "stalledDL, 50%, running 3.0h, no data for 2.0h (3/3)"
    ]


def test_a_dry_run_cycle_reports_and_removes_nothing(serve):
    apps = _Apps([_torrent(1)])
    actuator = serve(apps, dry_run=True)
    _cycles(actuator, autofix.CycleState(), autofix.GRACE_CYCLES)
    assert apps.deletes == []
    assert actuator.post[0].startswith("WOULD blocklist [Lidarr] Album 1")


def test_too_few_dht_nodes_removes_nothing_and_restarts_the_streaks(serve):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    apps = _Apps([_torrent(1)])
    actuator = serve(apps)
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES - 1)
    apps.dht_nodes = 0
    (summary,) = _cycles(actuator, state, 1)
    assert summary.startswith("lidarr refused: qBittorrent reports 0 DHT nodes")
    assert state.lidarr_streaks == {}
    apps.dht_nodes = 300
    _cycles(actuator, state, autofix.GRACE_CYCLES - 1)
    assert apps.deletes == []


def test_more_dead_than_the_cap_drains_longest_idle_first_instead_of_holding(serve):
    cap = autofix.MAX_ACTIONS_PER_CYCLE
    apps = _Apps(
        [_torrent(n, last_activity=NOW - (2 + n) * HOUR) for n in range(1, cap + 3)]
    )
    actuator = serve(apps)
    state = autofix.CycleState()
    _cycles(actuator, state, autofix.GRACE_CYCLES)
    assert apps.removed() == list(range(cap + 2, 2, -1))
    _cycles(actuator, state, 1)
    assert apps.removed() == list(range(cap + 2, 0, -1))


def test_an_unreachable_qbittorrent_fails_the_cycle_but_keeps_the_arr_verdict():
    actuator = autofix.LidarrActuator(
        lidarr=("http://127.0.0.1:9", "lidarr-key"),
        qbt=("http://127.0.0.1:9", "qbt-key"),
        post=_Posts(),
    )
    ok, msg = autofix.run_once(autofix.CycleState(), actuator)
    assert ok is False
    assert msg.startswith(
        "arr auto-block disabled (no API keys); autofix-bridge error: "
    )


def test_the_cycle_runs_the_lidarr_actuator_beside_sonarr_and_radarr(serve):
    apps = _Apps([_torrent(1, last_activity=0)])
    actuator = serve(apps)
    state = autofix.CycleState()
    verdicts = [autofix.run_once(state, actuator) for _ in range(autofix.GRACE_CYCLES)]
    assert verdicts[-1] == (
        True,
        "arr auto-block disabled (no API keys); "
        "lidarr 1 dead, 0 untracked, 1 checked, removed 1",
    )
    assert apps.removed() == [1]
