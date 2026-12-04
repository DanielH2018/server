import importlib.util
import json
import pathlib
import urllib.parse
import urllib.request

import pytest

# Load the bind-mounted script directly (not a package), mirroring monitor-bridge/test_check.py.
_SPEC = importlib.util.spec_from_file_location(
    "autofix", pathlib.Path(__file__).resolve().parent.parent / "files" / "autofix.py"
)
assert _SPEC and _SPEC.loader, "spec_from_file_location found no loader"
autofix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(autofix)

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
    error_message=None,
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
    if error_message is not None:
        it["errorMessage"] = error_message
    return it


def _item(**kwargs):
    """The parsed `QueueItem` of `_record(**kwargs)`."""
    return autofix.QueueItem.from_record(_record(**kwargs))


def test_dangerous_matches_executable_message_case_insensitively():
    msgs = ["Caution: Found EXECUTABLE File With Extension: '.exe'"]
    assert autofix.dangerous(msgs, PATTERNS) is True


def test_dangerous_ignores_benign_message():
    assert autofix.dangerous(["Waiting to import"], PATTERNS) is False


def test_dangerous_empty_is_false():
    assert autofix.dangerous([], PATTERNS) is False


def test_dangerous_matches_mixed_case_pattern():
    # patterns aren't pre-lowered by the caller here -> dangerous() must lower them itself
    assert autofix.dangerous(["found a Sample file"], ["SaMpLe"]) is True


def test_candidate_hard_bad_status_error():
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    assert autofix.is_candidate(_item(status="error"), PATTERNS) is True


def test_candidate_hard_bad_state_import_blocked():
    assert autofix.is_candidate(_item(state="importBlocked"), PATTERNS) is True


def test_title_hold_import_blocked_is_not_a_candidate():
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    # Blocklisting it grabs another release of the episode into the same hold.
    item = _item(
        status="warning",
        state="importBlocked",
        messages=["Episode has a TBA title and recently aired"],
    )
    assert autofix.is_candidate(item, PATTERNS) is False


def test_title_hold_beside_another_reason_is_a_candidate():
    item = _item(
        status="warning",
        state="importBlocked",
        messages=[
            "Episode has a TBA title and recently aired",
            "Not a Custom Format upgrade for existing episode file(s)",
        ],
    )
    assert autofix.is_candidate(item, PATTERNS) is True


def test_candidate_hard_bad_state_import_failed():
    assert autofix.is_candidate(_item(state="importFailed"), PATTERNS) is True


def test_plain_warning_is_not_a_candidate():
    # warning with no dangerous message -> notify-only (monitor-bridge pages it), not auto-blocked
    assert (
        autofix.is_candidate(
            _item(status="warning", messages=["Waiting to import"]), PATTERNS
        )
        is False
    )


def test_warning_with_dangerous_message_is_candidate():
    # the poisoned-.exe class
    assert (
        autofix.is_candidate(
            _item(
                status="warning",
                messages=["Caution: Found executable file with extension: '.exe'"],
            ),
            PATTERNS,
        )
        is True
    )


def test_import_pending_with_messages_is_not_a_candidate():
    assert (
        autofix.is_candidate(
            _item(
                state="importPending", messages=["Not an upgrade for existing episode"]
            ),
            PATTERNS,
        )
        is False
    )


def test_error_with_client_outage_phrase_in_errormessage_is_a_candidate():
    # No CLIENT_ERROR_PATTERNS exemption: a bare `error` is a candidate whatever its errorMessage
    # says.
    item = _item(status="error", error_message="qBittorrent is not responding")
    assert autofix.is_candidate(item, PATTERNS) is True


def test_error_with_release_carried_phrase_in_statusmessage_still_candidate():
    # A release name carrying a client-error phrase reaches statusMessages through import rejection
    # text; it must not exempt itself.
    item = _item(
        status="error",
        state="failedPending",
        messages=[
            "Episode S01E01 was not found in the grabbed release: "
            "[GRP] Show - 01 connection refused [1080p]"
        ],
    )
    assert autofix.is_candidate(item, PATTERNS) is True


def test_error_without_client_message_still_candidate():
    item = _item(status="error", messages=["Waiting to import"])
    assert autofix.is_candidate(item, PATTERNS) is True


def test_not_eligible_until_grace_met():
    streaks = {}
    assert autofix.eligible({"a"}, streaks, grace=3, max_actions=5) == ([], [])
    assert autofix.eligible({"a"}, streaks, grace=3, max_actions=5) == ([], [])
    assert autofix.eligible({"a"}, streaks, grace=3, max_actions=5) == (["a"], [])
    assert streaks["a"] == 3


def test_streak_resets_when_candidate_clears():
    streaks = {}
    autofix.eligible({"a"}, streaks, grace=3, max_actions=5)  # a=1
    autofix.eligible(set(), streaks, grace=3, max_actions=5)  # a cleared
    assert "a" not in streaks
    to_act, _ = autofix.eligible({"a"}, streaks, grace=3, max_actions=5)  # a=1 again
    assert to_act == []


def test_blast_radius_holds_and_acts_on_none():
    # 6 items all past grace, cap 5 -> act on none, hold all
    streaks = {k: 3 for k in "abcdef"}
    to_act, held = autofix.eligible(set("abcdef"), streaks, grace=3, max_actions=5)
    assert to_act == []
    assert held == sorted("abcdef")


def test_within_cap_all_act():
    streaks = {k: 3 for k in "abc"}
    to_act, held = autofix.eligible(set("abc"), streaks, grace=3, max_actions=5)
    assert to_act == sorted("abc")
    assert held == []


def test_exactly_at_cap_all_act():
    # 5 grace-met items, cap 5 -> all 5 act, none held (pins the strict `>` boundary)
    streaks = {k: 3 for k in "abcde"}
    to_act, held = autofix.eligible(set("abcde"), streaks, grace=3, max_actions=5)
    assert to_act == sorted("abcde")
    assert held == []


def test_item_key_stable_across_repeated_calls():
    it = _item(download_id="hash123", qid=7)
    assert autofix.item_key("Sonarr", it) == autofix.item_key("Sonarr", it)


def test_item_key_uses_download_id_when_present():
    it = _item(download_id="hash123", qid=7)
    assert autofix.item_key("Sonarr", it) == "Sonarr:dl:hash123"


def test_item_key_falls_back_to_queue_id_without_download_id():
    it = _item(download_id=None, qid=7)
    assert autofix.item_key("Sonarr", it) == "Sonarr:id:7"


def test_item_key_distinct_across_apps_for_same_id():
    # streak keys must not collide across apps
    sonarr_item = _item(download_id=None, qid=7)
    radarr_item = _item(download_id=None, qid=7)
    assert autofix.item_key("Sonarr", sonarr_item) != autofix.item_key(
        "Radarr", radarr_item
    )


def test_item_key_numeric_download_id_does_not_collide_with_id_fallback():
    # A numeric-string downloadId must not alias another item's same-numbered queue `id` fallback.
    dl_item = _item(download_id="7", qid=99)
    id_item = _item(download_id=None, qid=7)
    assert autofix.item_key("Sonarr", dl_item) == "Sonarr:dl:7"
    assert autofix.item_key("Sonarr", id_item) == "Sonarr:id:7"
    assert autofix.item_key("Sonarr", dl_item) != autofix.item_key("Sonarr", id_item)


def test_search_command_sonarr_series_level():
    cmd = autofix.search_command("Sonarr", _item(series_id=42))
    assert cmd == {"name": "SeriesSearch", "seriesId": 42}


def test_search_command_radarr_movie_level():
    cmd = autofix.search_command("Radarr", _item(movie_id=7))
    assert cmd == {"name": "MoviesSearch", "movieIds": [7]}


def test_search_command_missing_id_returns_none():
    assert autofix.search_command("Sonarr", _item()) is None


def test_item_reason_prefers_status_messages():
    it = _item(
        status="warning", messages=["Found executable file with extension: '.exe'"]
    )
    assert "executable" in autofix.item_reason(it)


def test_item_reason_falls_back_to_status():
    assert autofix.item_reason(_item(status="error")) == "error"


def test_format_action_dry_run_says_would():
    s = autofix.format_action(True, "Sonarr", "Bad.Release", "importBlocked", 3, 3)
    assert s.startswith("WOULD blocklist [Sonarr]")
    assert "(3/3)" in s


def test_format_action_live_says_blocklisted():
    s = autofix.format_action(False, "Radarr", "Bad.Movie", "error", 3, 3)
    assert s.startswith("Blocklisted + re-searched [Radarr]")


def test_sanitize_defuses_discord_mentions_and_backticks():
    assert "@" not in autofix.sanitize("@everyone `rm`")


def test_dry_run_enabled_true_for_explicit_true_values():
    assert autofix._dry_run_enabled("true") is True
    assert autofix._dry_run_enabled("1") is True


def test_dry_run_enabled_true_for_typo_value():
    # fail SAFE: an unrecognized/typo'd value must not fall through to live mode
    assert autofix._dry_run_enabled("ture") is True


def test_dry_run_enabled_true_for_empty_value():
    assert autofix._dry_run_enabled("") is True


def test_dry_run_enabled_false_for_explicit_disable_values():
    assert autofix._dry_run_enabled("false") is False
    assert autofix._dry_run_enabled("0") is False
    assert autofix._dry_run_enabled("no") is False
    assert autofix._dry_run_enabled("FALSE") is False


def _configure_sonarr_only(monkeypatch, request, delivered=True):
    """Points the cycle at Sonarr alone, answered by `request`; returns its Discord posts."""
    posts = []

    def post(msg):
        posts.append(msg)
        return delivered

    monkeypatch.setattr(autofix, "_request", request)
    monkeypatch.setattr(autofix, "post_discord", post)
    monkeypatch.setattr(autofix, "SONARR_API_KEY", "sonarr-key")
    monkeypatch.setattr(autofix, "RADARR_API_KEY", "")
    return posts


def _fake_request(records, calls):
    """A `_request` stand-in that answers the queue poll and records everything else.

    GETs (the queue poll) return the canned records; anything else (DELETE / /api/v3/command) is
    recorded instead of hitting the network.
    """

    def fake(url, method="GET", headers=None, data=None):
        if method == "GET":
            return {"records": records}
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


@pytest.mark.parametrize("delivered", [True, False])
def test_run_once_held_branch_makes_zero_mutating_calls(monkeypatch, delivered):
    # fact: k8s/roles/autofix-bridge/CLAUDE.md#Autonomous-role contract (it changes state with no human in the loop)
    n = autofix.MAX_ACTIONS_PER_CYCLE + 1
    records = [
        _record(status="error", download_id="dl-%d" % i, qid=i, series_id=100 + i)
        for i in range(n)
    ]
    items = [autofix.QueueItem.from_record(r) for r in records]
    calls = []
    posts = _configure_sonarr_only(
        monkeypatch, _fake_request(records, calls), delivered
    )
    monkeypatch.setattr(autofix, "DRY_RUN", False)

    streaks = {autofix.item_key("Sonarr", it): autofix.GRACE_CYCLES - 1 for it in items}
    state = autofix.CycleState(streaks)
    ok, msg = autofix.run_once(state)
    autofix.run_once(state)

    assert calls == []
    assert ok is False
    assert msg.startswith("Holding")
    # A delivered hold alert stays quiet the next cycle; an undelivered one is retried.
    assert posts == ([msg] if delivered else [msg, msg])


def test_a_queue_poll_with_no_body_fails_the_cycle_naming_the_app(monkeypatch):
    _configure_sonarr_only(monkeypatch, lambda url, **kwargs: None)

    assert autofix.run_once(autofix.CycleState()) == (
        False,
        "autofix-bridge error: Sonarr queue returned no JSON object",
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


def test_an_unreachable_sonarr_still_runs_the_lidarr_actuator(monkeypatch):
    dead = {
        "hash": "ab" * 20,
        "name": "Album",
        "state": "stalledDL",
        "progress": 0.5,
        "time_active": 3 * 3600,
        "last_activity": 0,
    }
    answers = {
        "/api/v2/transfer/info": {"dht_nodes": 300},
        "/api/v2/torrents/info": [dead],
        "/api/v1/queue": {
            "totalRecords": 1,
            "records": [{"id": 9, "downloadId": dead["hash"]}],
        },
    }

    def request(url, method="GET", headers=None, data=None):
        path = urllib.parse.urlsplit(url).path
        if path not in answers:
            raise OSError("connection refused: %s" % url)
        return answers[path]

    _configure_sonarr_only(monkeypatch, request)
    lidarr = autofix.LidarrActuator(
        lidarr=("http://lidarr", "k"), qbt=("http://qbt", "k"), dry_run=True, post=print
    )

    ok, msg = autofix.run_once(autofix.CycleState(), lidarr)

    assert ok is False
    assert msg.startswith("autofix-bridge error: connection refused: http://sonarr")
    assert msg.endswith("; lidarr 1 dead, 0 untracked, 1 checked, would remove 0")


def test_an_unchanged_held_set_is_not_a_change():
    state = autofix.CycleState()
    assert state.hold_changed(["a", "b"]) is True
    assert state.hold_changed(["b", "a"]) is False


def test_a_changed_held_set_is_a_change():
    state = autofix.CycleState()
    state.hold_changed(["a", "b"])
    assert state.hold_changed(["a"]) is True


def test_a_hold_that_clears_and_recurs_is_a_change():
    state = autofix.CycleState()
    state.hold_changed(["a"])
    state.hold_changed([])
    assert state.hold_changed(["a"]) is True


def test_the_hold_alert_names_the_apps_and_the_first_titles():
    held = [("Radarr", "Film.2024")] + [
        ("Sonarr", "Show.S01E%02d" % i) for i in range(4)
    ]
    msg = autofix.format_hold(held, 5)
    assert "Radarr 1, Sonarr 4" in msg
    assert (
        "[Radarr] Film.2024; [Sonarr] Show.S01E00; [Sonarr] Show.S01E01; and 2 more"
        in msg
    )


def test_run_once_no_api_keys_is_disabled_with_no_requests(monkeypatch):
    def fake(url, method="GET", headers=None, data=None):
        raise AssertionError("no HTTP call should happen with no API keys configured")

    monkeypatch.setattr(autofix, "_request", fake)
    monkeypatch.setattr(autofix, "SONARR_API_KEY", "")
    monkeypatch.setattr(autofix, "RADARR_API_KEY", "")

    ok, msg = autofix.run_once(autofix.CycleState())

    assert (ok, msg) == (True, "arr auto-block disabled (no API keys)")


class _NoBody:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b""


def _wired_autofix(monkeypatch):
    """A fresh autofix module whose Discord webhook is set, plus what it sends."""
    monkeypatch.setenv("ARR_DISCORD_WEBHOOK_URL", "https://discord.example/webhook")
    assert _SPEC and _SPEC.loader
    module = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(module)
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append(req)
        return _NoBody()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return module, sent


def test_post_discord_caps_an_over_long_report(monkeypatch):
    module, sent = _wired_autofix(monkeypatch)
    module.post_discord("r" * 5000)
    content = json.loads(sent[0].data)["content"]
    assert len(content) <= 2000
    assert content.endswith("…(truncated)")


def test_an_unknown_flag_exits_non_zero_without_starting_the_loop():
    with pytest.raises(SystemExit) as stopped:
        autofix.main(["--onec"])
    assert stopped.value.code != 0
