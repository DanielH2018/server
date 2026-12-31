"""stats_lib, the exporter skeleton that ships beside valheim_stats.py."""

import http.client
import sqlite3
import threading
from collections import Counter
from http.server import ThreadingHTTPServer
from unittest import mock

import pytest
import stats_lib
from hypothesis import given
from hypothesis import strategies as st

# The handler reads this instant on every request, so the /healthz verdict is a fixed distance from
# `health_max_age`.
NOW = 1_780_000_000.0


def test_extract_entries_sorts_ascending():
    payload = {
        "data": {
            "result": [
                {"values": [["20", "b"], ["10", "a"]]},
            ]
        }
    }
    assert stats_lib.extract_entries(payload) == [(10, "a"), (20, "b")]


def test_extract_entries_handles_an_empty_result():
    assert stats_lib.extract_entries({"data": {"result": []}}) == []


@pytest.mark.parametrize(
    "payload",
    [{"data": None}, {"data": {"result": None}}, {"data": {"result": [None]}}],
    ids=["null-data", "null-result", "null-stream"],
)
def test_extract_entries_raises_on_a_null_envelope(payload):
    with pytest.raises(ValueError, match="loki answer"):
        stats_lib.extract_entries(payload)


def test_build_query_range_url_carries_the_query_and_window():
    url = stats_lib.build_query_range_url(
        "http://loki:3100/", '{container="x"}', 100, 200, 5000
    )
    assert url.startswith("http://loki:3100/loki/api/v1/query_range?")
    assert "start=101" in url  # (start_ns, end_ns] — exclusive start, so start+1
    assert "end=200" in url
    assert "limit=5000" in url


def test_escape_label_value_escapes_backslash_quote_and_newline():
    assert stats_lib.escape_label_value('He said "hi"\\n') == 'He said \\"hi\\"\\\\n'


class _FakeStore:
    def __init__(self):
        self.saved = []

    def save(self, state, cursor_ns, events=()):
        self.saved.append((cursor_ns, list(events)))


def _paging_fetch(log):
    """A fake Loki over `log`: (start, end] forward, one page of at most `limit`."""
    ordered = sorted(log, key=lambda entry: entry[0])
    calls = []

    def fetch(start_ns, end_ns, limit):
        calls.append(start_ns)
        assert len(calls) <= 200, "run_cycle stopped making progress"
        return [e for e in ordered if start_ns < e[0] <= end_ns][:limit]

    return fetch


def _run_cycles(log, end_points, page_limit):
    """Runs one cycle per end point and returns (applied entries, store, cursor)."""
    applied = []

    def apply_fn(state, entries):
        applied.extend(entries)
        return list(entries), max(ts for ts, _ in entries)

    store = _FakeStore()
    fetch = _paging_fetch(log)
    cursor = 0
    for end_ns in end_points:
        cursor = stats_lib.run_cycle(
            _FakeState(), store, cursor, end_ns, fetch, apply_fn, page_limit
        )
    return applied, store, cursor


def test_run_cycle_steps_past_a_timestamp_that_fills_the_largest_loki_page():
    cap = stats_lib.LOKI_MAX_ENTRIES
    log = [(1, "a")] * (cap + 1) + [(2, "b")]
    applied, _, cursor = _run_cycles(log, [9], page_limit=cap)
    assert applied == [(1, "a")] * cap + [(2, "b")]
    assert cursor == 2


@given(
    log=st.lists(st.tuples(st.integers(1, 6), st.sampled_from("abc")), max_size=20),
    end_points=st.lists(st.integers(0, 7), min_size=1, max_size=4).map(sorted),
    page_limit=st.integers(1, 5),
)
def test_run_cycle_applies_exactly_the_entries_up_to_end_ns(
    log, end_points, page_limit
):
    applied, store, _ = _run_cycles(log, end_points, page_limit)
    expected = Counter()
    for ts in {ts for ts, _ in log if ts <= end_points[-1]}:
        # A timestamp that holds more than a page gives its first page and no more.
        expected.update([e for e in log if e[0] == ts][:page_limit])
    assert Counter(applied) == expected
    assert Counter(e for _, events in store.saved for e in events) == expected


class _FullStore(_FakeStore):
    def save(self, state, cursor_ns, events=()):
        raise sqlite3.OperationalError("database or disk is full")


def test_a_page_whose_save_fails_leaves_the_state_as_it_was_before_the_page():
    state = _FakeState()
    state.players = {"Bob": 1}

    def apply_fn(state, entries):
        state.players["Bob"] += len(entries)
        return list(entries), entries[-1][0]

    with pytest.raises(sqlite3.OperationalError):
        stats_lib.run_cycle(
            state, _FullStore(), 0, 9, _paging_fetch([(1, "a")]), apply_fn, 5
        )
    assert state.players == {"Bob": 1}


class _Stop(BaseException):
    """Ends poll_forever's loop from the sleep between cycles."""


def test_poll_forever_stamps_last_poll_ok_after_a_cycle():
    ps = stats_lib.PollState("state")
    described = []

    def fake_run_cycle(state, store, cursor, end_ns, fetch, apply_fn, page_limit):
        return cursor + 1

    with (
        mock.patch("stats_lib.run_cycle", fake_run_cycle),
        mock.patch("stats_lib.time.sleep", side_effect=_Stop),
        pytest.raises(_Stop),
    ):
        stats_lib.poll_forever(
            ps,
            store=None,
            cursor=0,
            fetch=None,
            apply_fn=None,
            poll_interval=20,
            on_poll_ok=lambda state: described.append(state) or "described",
        )
    assert ps.last_poll_ok > 0.0
    assert described == ["state"]


def test_poll_forever_logs_and_continues_on_a_cycle_exception():
    ps = stats_lib.PollState("state")
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise RuntimeError("loki unreachable")

    logged = []
    with (
        mock.patch("stats_lib.run_cycle", boom),
        mock.patch("stats_lib.log", lambda *args: logged.append(args)),
        mock.patch("stats_lib.time.sleep", side_effect=_Stop),
        pytest.raises(_Stop),
    ):
        stats_lib.poll_forever(
            ps,
            store=_FakeRunStore(),
            cursor=0,
            fetch=None,
            apply_fn=None,
            poll_interval=20,
            on_poll_ok=lambda state: "unused",
        )
    assert calls["n"] == 1
    assert ps.last_poll_ok == 0.0  # never stamped — the cycle raised before it could
    assert any("poll error:" in args for args in logged)


def test_poll_forever_does_not_reapply_pages_saved_before_a_fetch_failed():
    pages = _paging_fetch([(1, "a"), (2, "b"), (3, "c")])
    applied = []
    calls = []

    def fetch(start_ns, end_ns, limit):
        calls.append(start_ns)
        if len(calls) == 2:
            raise RuntimeError("loki unreachable")
        return pages(start_ns, end_ns, limit)

    def apply_fn(state, entries):
        applied.extend(entries)
        return list(entries), entries[-1][0]

    with mock.patch("stats_lib.time.sleep", side_effect=[None, _Stop]):
        with pytest.raises(_Stop):
            stats_lib.poll_forever(
                stats_lib.PollState(_FakeState()),
                _FakeRunStore(),
                cursor=0,
                fetch=fetch,
                apply_fn=apply_fn,
                page_limit=2,
                poll_interval=20,
                on_poll_ok=lambda state: "ok",
            )
    assert applied == [(1, "a"), (2, "b"), (3, "c")]


def test_make_handler_serves_metrics_and_healthz_over_a_real_socket():
    ps = stats_lib.PollState("the-state")
    ps.last_poll_ok = NOW

    def render(state, now):
        return "metric_x 1\n" if state == "the-state" else "wrong-state\n"

    handler_cls = stats_lib.make_handler(
        ps, render, health_max_age=30, clock=lambda: NOW
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)

    def get(path: str) -> tuple[int, bytes]:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()

    try:
        assert get("/metrics") == (200, b"metric_x 1\n")
        assert get("/healthz")[0] == 200
        assert get("/nope")[0] == 404
        ps.last_poll_ok = NOW - 1000  # long past health_max_age
        assert get("/healthz")[0] == 503
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


class _TinyStore(stats_lib.SqliteStore):
    """Minimal subclass: one per-game table, no state to load."""

    def _init_game_schema(self, conn):
        conn.execute("CREATE TABLE IF NOT EXISTS players(name TEXT PRIMARY KEY)")

    def load_state(self):
        return _FakeState()

    def write_state(self, conn, state):
        if state == "fail":
            conn.execute("INSERT INTO players(name) VALUES('p')")
            raise sqlite3.OperationalError("database or disk is full")


def test_sqlite_store_creates_the_shared_and_per_game_tables_and_round_trips_the_cursor(
    tmp_path,
):
    db = str(tmp_path / "stats.db")
    with _TinyStore(db) as store:
        tables = {
            row[0]
            for row in store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"cursor", "events", "players"} <= tables
        assert store.get_cursor() == 0
        store.save(None, 4_200, [(1, "p", "join", "raw")])
        assert store.get_cursor() == 4_200
        assert store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    with _TinyStore(db) as reopened:
        assert reopened.get_cursor() == 4_200


def test_a_failed_save_leaves_no_row_for_the_next_save_to_commit(tmp_path):
    with _TinyStore(str(tmp_path / "stats.db")) as store:
        events = [(1, "p", "join", "raw")]
        with pytest.raises(sqlite3.OperationalError):
            store.save("fail", 4_200, events)
        store.save(None, 4_200, events)
        assert store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert store.conn.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 0


class _FakeState:
    def __init__(self):
        self.players = {}


class _FakeRunStore(_FakeStore):
    def __init__(self, cursor=0):
        super().__init__()
        self._cursor = cursor

    def load_state(self):
        return _FakeState()

    def get_cursor(self):
        return self.saved[-1][0] if self.saved else self._cursor


def test_run_serves_metrics_and_polls_from_the_stored_cursor():
    config = stats_lib.RunConfig(
        service_name="test-stats",
        loki_url="http://loki:3100",
        backfill_days=36500,  # keeps the stored cursor below inside the window
        poll_interval=20,
        metrics_port=9420,
        health_max_age=90,
    )
    store = _FakeRunStore(cursor=1_000)
    fetches = []

    def fake_fetch(start_ns, end_ns, limit):
        fetches.append(start_ns)
        return [(2_000, "a")]

    with (
        mock.patch.object(stats_lib, "start_metrics_server") as start_server,
        mock.patch("stats_lib.time.sleep", side_effect=_Stop),
        pytest.raises(_Stop),
    ):
        stats_lib.run(
            config,
            store,
            fake_fetch,
            lambda state, entries: (list(entries), entries[-1][0]),
            lambda state, now: "x 1\n",
            lambda state: "0 players",
        )

    assert start_server.call_args.args[1] == 9420
    assert fetches == [1_000]
    assert [c for c, _ in store.saved] == [2_000]
