"""Health verdicts for n8n, the *arr queues and Prowlarr's indexers."""

from datetime import datetime, timezone, timedelta

from dataclasses import replace

import pytest

import checks.service
from _fake_sources import FakeSources
from bridge.types import CheckResult


N8N_NOW = datetime(2026, 6, 8, 12, 0, 0, tzinfo=timezone.utc)
N8N_ISO = N8N_NOW.isoformat()  # check_n8n gets the same instant, not wall time


def _n8n_ago(minutes):
    return (N8N_NOW - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _workflows(*items):
    """items: (id, name, active) tuples -> n8n /workflows payload."""
    return {"data": [{"id": i, "name": n, "active": a} for i, n, a in items]}


def _errors(*items):
    """items: (exec_id, workflowId, ago_min) tuples -> n8n /executions?status=error payload."""
    return {
        "data": [
            {"id": eid, "workflowId": w, "status": "error", "stoppedAt": _n8n_ago(m)}
            for eid, w, m in items
        ]
    }


def _run(wf, ex, state, window_s=7200):
    return checks.service.n8n_update_streaks(wf, ex, state, N8N_NOW, window_s)


def test_n8n_streak_advances_once_per_new_failure():
    wf = _workflows(("1", "Prod Flow", True))
    state = {}
    assert _run(wf, _errors(("e1", "1", 5)), state) == {"Prod Flow": 1}
    # same failure still newest (no new run) -> held at 1, not double-counted across cycles
    assert _run(wf, _errors(("e1", "1", 5)), state) == {"Prod Flow": 1}
    # a new failure -> streak 2
    assert _run(wf, _errors(("e2", "1", 1), ("e1", "1", 5)), state) == {"Prod Flow": 2}


def test_n8n_streak_resets_when_failure_ages_past_window():
    wf = _workflows(("1", "Prod Flow", True))
    state = {"1": {"last_id": "e1", "streak": 2}}
    # newest error is 3h old, window 2h -> recovered/idle -> reset, drops out
    assert _run(wf, _errors(("e1", "1", 180)), state) == {}
    assert state["1"]["streak"] == 0


def test_n8n_verdict_systemic_pages_before_consecutive():
    # two workflows each failing twice (< consecutive_max 3) -> systemic, one alert
    ok, msg = checks.service.n8n_verdict({"A Flow": 2, "B Flow": 2}, 3, 2, 2)
    assert not ok and "systemic" in msg and "2 workflows" in msg


def test_n8n_names_each_failing_workflow():
    single = CheckResult.of(checks.service.n8n_verdict({"A Flow": 3}, 3, 2, 2))
    systemic = CheckResult.of(
        checks.service.n8n_verdict({"A Flow": 2, "B Flow": 2}, 3, 2, 2)
    )
    assert single.details == ("A Flow",)
    assert systemic.details == ("A Flow", "B Flow")


def test_n8n_missing_stoppedat_falls_back_to_startedat():
    wf = _workflows(("1", "Prod Flow", True))
    ex = {
        "data": [
            {"id": "e1", "workflowId": "1", "status": "error", "startedAt": _n8n_ago(5)}
        ]
    }
    assert checks.service.n8n_update_streaks(wf, ex, {}, N8N_NOW, 7200) == {
        "Prod Flow": 1
    }


def test_n8n_check_down_after_consecutive_failures(seq, cfg, state):
    # a workflow pages only once its streak reaches N8N_CONSECUTIVE_MAX (3) distinct failures
    cfg = replace(cfg, N8N_API_KEY="x")
    wf = {"data": [{"id": "1", "name": "Prod Flow", "active": True}]}

    def cycle(eid):
        ex = {
            "data": [
                {"id": eid, "workflowId": "1", "status": "error", "stoppedAt": N8N_ISO}
            ]
        }
        return checks.service.check_n8n(
            cfg, FakeSources(state=state, get_json=seq(wf, ex)), now=N8N_NOW
        )

    assert cycle("e1")[0]  # streak 1 -> up
    assert cycle("e2")[0]  # streak 2 -> up
    ok, msg = cycle("e3")  # streak 3 -> down
    assert not ok
    assert "Prod Flow" in msg and "consecutive" in msg


def _queue(*records):
    return {"totalRecords": len(records), "records": list(records)}


@pytest.mark.parametrize(
    ("app", "status", "state", "messages", "reason"),
    [
        pytest.param("Sonarr", "ok", "importBlocked", [], "ok", id="import_blocked"),
        # Upstream's trackedDownloadStatus enum is ok/warning/error.
        pytest.param("Radarr", "error", "downloading", [], "error", id="error_status"),
        pytest.param("Sonarr", "ok", "importFailed", [], "ok", id="import_failed"),
        pytest.param(
            "Radarr",
            "ok",
            "importPending",
            ["Not a valid video file"],
            "Not a valid video file",
            id="import_pending_with_a_message",
        ),
    ],
)
def test_queue_warnings_flags_each_blocked_shape(app, status, state, messages, reason):
    q = _queue(
        {
            "title": "Bad.Release",
            "trackedDownloadStatus": status,
            "trackedDownloadState": state,
            "statusMessages": [{"title": "x", "messages": messages}],
        }
    )
    [(_, title, why)] = checks.service.queue_warnings(q, app)
    assert title == "Bad.Release"
    assert why == reason


def test_queue_warnings_import_pending_without_messages_is_ok():
    # Ordinary just-finished-downloading queue item — not a problem.
    q = _queue(
        {
            "title": "Fine.Release",
            "trackedDownloadStatus": "ok",
            "trackedDownloadState": "importPending",
        }
    )
    assert checks.service.queue_warnings(q, "Sonarr") == []


def test_queue_warnings_multiple_records_all_named():
    q = _queue(
        {
            "title": "Bad One",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
        },
        {
            "title": "Good One",
            "trackedDownloadStatus": "ok",
            "trackedDownloadState": "downloading",
        },
        {
            "title": "Bad Two",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
        },
    )
    offenders = checks.service.queue_warnings(q, "Sonarr")
    titles = {t for _, t, _ in offenders}
    assert titles == {"Bad One", "Bad Two"}


def test_arr_queue_down_on_sonarr_warning(cfg):
    cfg = replace(cfg, SONARR_API_KEY="x")
    q = _queue(
        {
            "title": "Poisoned.Episode.S01E01.exe",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
            "statusMessages": [{"title": "x", "messages": ["Found executable file"]}],
        }
    )
    src = FakeSources(get_json=lambda *a, **k: q)
    result = CheckResult.of(checks.service.check_arr_queue(cfg, src))
    assert not result.ok
    assert "Sonarr" in result.msg
    assert "Poisoned.Episode.S01E01.exe" in result.msg
    assert result.details == ("Sonarr: Poisoned.Episode.S01E01.exe",)


def _unreachable(*_a, **_k):
    raise OSError(
        "radarr.homelab.svc.cluster.local:7878: [Errno 111] Connection refused"
    )


def test_the_third_straight_unreachable_cycle_pages(cfg):
    # A rolling *arr refuses connections for a cycle or two.
    cfg = replace(cfg, RADARR_API_KEY="x")
    src = FakeSources(get_json=_unreachable)
    for _ in range(2):
        assert checks.service.check_arr_queue(cfg, src)[0]
    ok, msg = checks.service.check_arr_queue(cfg, src)
    assert not ok
    assert "Radarr unreachable" in msg
    assert "Errno 111" in msg


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ({"totalRecords": 0}, "answered no page"),
        ({"totalRecords": 2, "records": [{}]}, "holds 2 records and returned 1"),
    ],
    ids=["no_records_key", "short_page"],
)
def test_a_queue_reply_that_is_not_a_full_page_fails_the_first_cycle(cfg, reply, error):
    cfg = replace(cfg, RADARR_API_KEY="x")
    src = FakeSources(get_json=lambda *a, **k: reply)
    with pytest.raises(ValueError, match="Radarr's queue " + error):
        checks.service.check_arr_queue(cfg, src)


def test_a_reachable_arr_resets_the_fetch_streak(cfg, state):
    cfg = replace(cfg, RADARR_API_KEY="x")
    down = FakeSources(state=state, get_json=_unreachable)
    assert checks.service.check_arr_queue(cfg, down)[0]
    assert checks.service.check_arr_queue(
        cfg, FakeSources(state=state, get_json=lambda *a, **k: _queue())
    )[0]
    ok, msg = checks.service.check_arr_queue(cfg, down)
    assert ok, msg
    assert "down streak 1/3" in msg


def test_arr_queue_down_on_radarr_warning(cfg):
    cfg = replace(cfg, RADARR_API_KEY="x")
    q = _queue(
        {
            "title": "Bad.Movie.2026",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
        }
    )
    src = FakeSources(get_json=lambda *a, **k: q)
    ok, msg = checks.service.check_arr_queue(cfg, src)
    assert not ok
    assert "Radarr" in msg
    assert "Bad.Movie.2026" in msg


def test_arr_queue_urls_include_unknown_items_flags(cfg):
    # Both flags default FALSE upstream, hiding exactly the unmapped/poisoned queue items
    # this check exists for. Pin BOTH spellings, Sonarr's and Radarr's.
    cfg = replace(cfg, SONARR_API_KEY="x", RADARR_API_KEY="x")
    calls = []

    def fake_get_json(url, headers=None):
        calls.append(url)
        return _queue()

    ok, _ = checks.service.check_arr_queue(cfg, FakeSources(get_json=fake_get_json))
    assert ok
    sonarr_url = next(u for u in calls if "sonarr" in u)
    radarr_url = next(u for u in calls if "radarr" in u)
    assert "includeUnknownSeriesItems=true" in sonarr_url
    assert "includeUnknownMovieItems=true" in radarr_url


INX_NOW = datetime(2026, 7, 4, 12, 0, 0, tzinfo=timezone.utc)


INX_NAMES = {1: "EZTV", 2: "1337x", 3: "YTS"}


def _status(*entries):
    """Prowlarr /api/v1/indexerstatus payload from (indexerId, initialFailure) pairs."""
    return [{"indexerId": iid, "initialFailure": init} for iid, init in entries]


def test_indexers_down_multiple_sorted_worst_first():
    status = _status(
        (1, "2026-07-04T11:40:00Z"),  # EZTV 20m -> below gate
        (2, "2026-07-04T11:00:00Z"),  # 1337x 60m
        (3, "2026-07-04T11:25:00Z"),  # YTS 35m
    )
    out = checks.service.indexers_down(status, INX_NAMES, INX_NOW, 30)
    assert [n for n, _ in out] == ["1337x", "YTS"]  # 60m before 35m; EZTV excluded


def test_indexers_down_ignore_only_named_indexer():
    status = _status(
        (1, "2026-07-04T11:00:00Z"),  # EZTV 60m -> ignored
        (2, "2026-07-04T11:00:00Z"),  # 1337x 60m -> still flagged
    )
    out = checks.service.indexers_down(status, INX_NAMES, INX_NOW, 30, ignore={"eztv"})
    assert [n for n, _ in out] == ["1337x"]


def test_prowlarr_indexers_down_on_sustained(seq, cfg):
    cfg = replace(cfg, PROWLARR_API_KEY="k", PROWLARR_INDEXER_MIN_DOWN_MIN=30.0)
    status = _status(
        (1, "2000-01-01T00:00:00Z")
    )  # ancient -> definitely over threshold
    indexers = [{"id": 1, "name": "EZTV"}]
    # status, then indexer list
    src = FakeSources(get_json=seq(status, indexers))
    result = CheckResult.of(checks.service.check_prowlarr_indexers(cfg, src))
    assert result.ok is False
    assert "EZTV down" in result.msg
    assert result.details == ("EZTV",)


def test_prowlarr_indexers_ignore_list_suppresses_page(seq, cfg):
    cfg = replace(cfg, PROWLARR_API_KEY="k", PROWLARR_INDEXER_IGNORE="The Pirate Bay")
    status = _status((1, "2000-01-01T00:00:00Z"))  # ancient -> over threshold
    indexers = [{"id": 1, "name": "The Pirate Bay"}]
    src = FakeSources(get_json=seq(status, indexers))
    ok, msg = checks.service.check_prowlarr_indexers(cfg, src)
    assert ok is True
    assert "ok" in msg
