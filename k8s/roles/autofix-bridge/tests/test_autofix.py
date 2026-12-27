import urllib.parse

import pytest

import autofix

PATTERNS = ["executable file with extension", "potentially dangerous", "sample"]


def _record(
    status=None,
    state=None,
    messages=None,
    download_id: str | None = "d1",
    qid=1,
    series_id=None,
    movie_id=None,
    title="Some.Release",
):
    it = {
        "trackedDownloadStatus": status,
        "trackedDownloadState": state,
        "downloadId": download_id,
        "id": qid,
        "title": title,
    }
    if messages is not None:
        it["statusMessages"] = [{"title": title, "messages": messages}]
    if series_id is not None:
        it["seriesId"] = series_id
    if movie_id is not None:
        it["movieId"] = movie_id
    return it


def _item(**kwargs):
    """The parsed `QueueItem` of `_record(**kwargs)`."""
    return autofix.QueueItem.from_record(_record(**kwargs))


def test_candidate_hard_bad_status_error():
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    assert autofix.is_candidate(_item(status="error"), PATTERNS) is True


@pytest.mark.parametrize("state", ["importBlocked", "importFailed"])
def test_candidate_hard_bad_state(state):
    assert autofix.is_candidate(_item(state=state), PATTERNS) is True


def test_warning_with_dangerous_message_is_candidate():
    # The *arr apps capitalise their messages, so the match must fold case.
    message = "Caution: Found EXECUTABLE File With Extension: '.exe'"
    item = _item(status="warning", messages=[message])
    assert autofix.is_candidate(item, PATTERNS) is True


@pytest.mark.parametrize(
    "fields",
    [
        # Notify only: monitor-bridge pages it.
        {"status": "warning", "messages": ["Waiting to import"]},
        {
            "state": "importPending",
            "messages": ["Not an upgrade for existing episode"],
        },
    ],
    ids=["a_plain_warning", "import_pending_with_a_message"],
)
def test_an_item_that_may_clear_itself_is_not_a_candidate(fields):
    assert autofix.is_candidate(_item(**fields), PATTERNS) is False


def test_item_key_numeric_download_id_does_not_collide_with_id_fallback():
    # A numeric-string downloadId must not alias another item's same-numbered queue `id` fallback.
    dl_item = _item(download_id="7", qid=99)
    id_item = _item(download_id=None, qid=7)
    assert autofix.item_key("Sonarr", dl_item) == "Sonarr:dl:7"
    assert autofix.item_key("Sonarr", id_item) == "Sonarr:id:7"
    assert autofix.item_key("Sonarr", dl_item) != autofix.item_key("Sonarr", id_item)


def test_search_command_radarr_movie_level():
    cmd = autofix.search_command("Radarr", _item(movie_id=7))
    assert cmd == {"name": "MoviesSearch", "movieIds": [7]}


def test_search_command_missing_id_returns_none():
    assert autofix.search_command("Sonarr", _item()) is None


def test_dry_run_enabled_true_for_typo_value():
    # fail SAFE: an unrecognized/typo'd value must not fall through to live mode
    assert autofix._dry_run_enabled("ture") is True


def _configure_sonarr_only(monkeypatch, request):
    """Points the cycle at Sonarr alone, answered by `request`."""
    monkeypatch.setattr(autofix, "_request", request)
    monkeypatch.setattr(autofix, "SONARR_API_KEY", "sonarr-key")
    monkeypatch.setattr(autofix, "RADARR_API_KEY", "")


def _fake_request(records, calls):
    """A `_request` stand-in that answers the queue poll and records everything else.

    GETs (the queue poll) return the canned records; anything else (DELETE / /api/v3/command) is
    recorded instead of hitting the network.
    """

    def fake(url, method="GET", headers=None, data=None):
        if method == "GET":
            return {"totalRecords": len(records), "records": records}
        calls.append((method, url, data))
        return None

    return fake


def test_run_once_dry_run_makes_zero_mutating_calls(monkeypatch):
    record = _record(status="error", download_id=None, qid=7, series_id=42)
    calls = []
    _configure_sonarr_only(monkeypatch, _fake_request([record], calls))
    monkeypatch.setattr(autofix, "DRY_RUN", True)

    key = autofix.item_key("Sonarr", autofix.QueueItem.from_record(record))
    streaks = {key: autofix.GRACE_CYCLES - 1}
    ok, _msg = autofix.run_once(autofix.CycleState(streaks))

    assert calls == []
    assert ok is True


def test_run_once_live_deletes_then_searches_in_order(monkeypatch):
    record = _record(status="error", download_id=None, qid=7, series_id=42)
    calls = []
    _configure_sonarr_only(monkeypatch, _fake_request([record], calls))
    monkeypatch.setattr(autofix, "DRY_RUN", False)

    key = autofix.item_key("Sonarr", autofix.QueueItem.from_record(record))
    streaks = {key: autofix.GRACE_CYCLES - 1}
    ok, _msg = autofix.run_once(autofix.CycleState(streaks))

    assert ok is True
    assert len(calls) == 2
    method, url, data = calls[0]
    assert method == "DELETE"
    assert url.endswith("/api/v3/queue/7?removeFromClient=true&blocklist=true")
    method, url, data = calls[1]
    assert method == "POST"
    assert url.endswith("/api/v3/command")
    assert data == {"name": "SeriesSearch", "seriesId": 42}


def test_a_queue_poll_with_no_body_fails_the_cycle_naming_the_app(monkeypatch):
    _configure_sonarr_only(monkeypatch, lambda url, **kwargs: None)

    assert autofix.run_once(autofix.CycleState()) == (
        False,
        "autofix-bridge error: Sonarr's queue answered no page of records",
    )


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ({"totalRecords": 0}, "answered no page of records"),
        ({"totalRecords": 2, "records": [_record()]}, "holds 2 records and returned 1"),
    ],
    ids=["no_records_key", "short_page"],
)
def test_a_queue_reply_that_is_not_a_full_page_fails_the_cycle(
    monkeypatch, reply, error
):
    _configure_sonarr_only(monkeypatch, lambda url, **kwargs: reply)

    assert autofix.run_once(autofix.CycleState()) == (
        False,
        "autofix-bridge error: Sonarr's queue %s" % error,
    )


def test_a_malformed_record_fails_the_cycle_before_any_action(monkeypatch):
    # A well-formed grace-met candidate shares the poll with a record that has no id; the
    # cycle decides on neither, so no streak advances.
    good = _record(status="error", download_id="dl-1", qid=1, series_id=42)
    bad = _record(status="error", download_id="dl-2")
    del bad["id"]
    calls = []
    _configure_sonarr_only(monkeypatch, _fake_request([good, bad], calls))
    key = autofix.item_key("Sonarr", autofix.QueueItem.from_record(good))
    state = autofix.CycleState({key: autofix.GRACE_CYCLES - 1})

    ok, msg = autofix.cycle_verdict(state)

    assert (ok, msg) == (False, "autofix-bridge error: queue record has no id")
    assert state.streaks == {key: autofix.GRACE_CYCLES - 1}
    assert calls == []


def test_an_unreachable_sonarr_still_runs_both_lidarr_actuators(monkeypatch):
    dead = {
        "hash": "ab" * 20,
        "name": "Album",
        "state": "stalledDL",
        "progress": 0.5,
        "time_active": 3 * 3600,
        "last_activity": 0,
    }
    failed = {
        "id": 9,
        "downloadId": dead["hash"],
        "albumId": 1,
        "title": "Artist - Album",
        "trackedDownloadState": "importFailed",
        "statusMessages": [{"title": "01.mp3", "messages": ["Has missing tracks"]}],
    }
    answers = {
        "/api/v2/transfer/info": {"dht_nodes": 300},
        "/api/v2/torrents/info": [dead],
        "/api/v1/queue": {"totalRecords": 1, "records": [failed]},
    }

    def request(url, method="GET", headers=None, data=None):
        path = urllib.parse.urlsplit(url).path
        if path not in answers:
            raise OSError("connection refused: %s" % url)
        return answers[path]

    _configure_sonarr_only(monkeypatch, request)
    lidarr = autofix.LidarrActuator(
        lidarr=("http://lidarr", "k"), qbt=("http://qbt", "k"), dry_run=True
    )
    imports = autofix.ImportsActuator(
        lidarr=("http://lidarr", "k"), dry_run=True, request=request
    )

    ok, msg = autofix.run_once(autofix.CycleState(), lidarr, imports)

    assert ok is False
    assert msg.startswith("autofix-bridge error: connection refused: http://sonarr")
    assert msg.endswith(
        "; lidarr 1 dead, 0 untracked, 1 checked, would remove 0"
        "; imports 1 failed, 0 import, 0 blocklist, 0 dismiss"
    )
