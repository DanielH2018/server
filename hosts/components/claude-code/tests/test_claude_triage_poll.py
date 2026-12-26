"""Behaviour of the poller that claude-triage-poll.timer runs every two minutes.

Each test drives `step` or `main` through its seams: no Prometheus, no systemctl.
"""

import fcntl
import io
import json
import os
from datetime import datetime, timezone

import claude_triage_poll as poll
import claude_triage_run as run
import pytest
from urllib.error import URLError

T0 = datetime(2026, 10, 15, 18, 30, tzinfo=timezone.utc).timestamp()
DOWN = {"alert:TargetDown:sonarr": {"source": "alertmanager", "monitor": "TargetDown"}}


def advance(
    state,
    down,
    hold=False,
    muted=False,
    unknown: set[str] | frozenset[str] = frozenset(),
    routes=None,
):
    """One poll; unless `routes` says otherwise, every fall in `down` is routed."""
    if routes is None:
        routes = {e["monitor"]: "triage" for e in (down or {}).values()}
    return poll.step(state, down, hold, muted, T0, 2, 3, routes, unknown)


def test_the_first_poll_records_what_is_down_and_starts_nothing() -> None:
    state, episodes = advance({}, DOWN)
    assert episodes == []
    # Still down on the next polls: it was down before the poller looked, so no episode.
    state, episodes = advance(state, DOWN)
    state, episodes = advance(state, DOWN)
    assert episodes == []


def test_a_fall_opens_one_episode_once_it_has_held_for_the_streak() -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    state, _ = advance({}, {})
    state, episodes = advance(state, DOWN)
    assert episodes == []  # one poll is a flap
    state, episodes = advance(state, DOWN)
    assert [e["monitor"] for e in episodes] == ["TargetDown"]
    state, episodes = advance(state, DOWN)
    assert episodes == []  # still the same episode


def test_a_flap_that_recovers_before_the_streak_opens_nothing() -> None:
    state, _ = advance({}, {})
    state, _ = advance(state, DOWN)
    state, _ = advance(state, {})
    state, episodes = advance(state, DOWN)
    assert episodes == []


def test_a_recovery_closes_the_episode_so_the_next_fall_is_new() -> None:
    state, _ = advance({}, {})
    state, _ = advance(state, DOWN)
    state, _ = advance(state, DOWN)
    state, _ = advance(state, {})
    assert state["keys"] == {}
    state, _ = advance(state, DOWN)
    state, episodes = advance(state, DOWN)
    assert len(episodes) == 1


def test_a_failed_read_keeps_the_state_rather_than_reading_as_recovered() -> None:
    state, _ = advance({}, {})
    state, _ = advance(state, DOWN)
    state, _ = advance(state, DOWN)
    held, episodes = advance(state, None)
    assert held == state
    assert episodes == []
    # The monitor never recovered, so the poll after the outage opens nothing.
    _, episodes = advance(held, DOWN)
    assert episodes == []


def test_more_falls_than_the_storm_size_make_one_storm_episode() -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    down = {
        f"alert:A{i}:": {"source": "alertmanager", "monitor": f"m{i}"} for i in range(4)
    }
    state, _ = advance({}, {})
    state, _ = advance(state, down)
    _, episodes = advance(state, down)
    (storm,) = episodes
    assert storm["storm"] is True
    assert [d["monitor"] for d in storm["down"]] == ["m0", "m1", "m2", "m3"]


def test_falls_up_to_the_storm_size_each_get_their_own_episode() -> None:
    down = {
        f"alert:A{i}:": {"source": "alertmanager", "monitor": f"m{i}"} for i in range(3)
    }
    state, _ = advance({}, {})
    state, _ = advance(state, down)
    _, episodes = advance(state, down)
    assert len(episodes) == 3


def test_an_unrouted_fall_is_skipped_once_and_never_makes_a_storm() -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    down = {f"alert:W{i}:": {"monitor": f"w{i}"} for i in range(4)}
    down["alert:TargetDown:sonarr"] = {"monitor": "TargetDown", "service": "sonarr"}
    routes = {"TargetDown": "triage"}
    state, _ = advance({}, {}, routes=routes)
    state, _ = advance(state, down, routes=routes)
    state, episodes = advance(state, down, routes=routes)
    assert [e["monitor"] for e in episodes if e.get("skipped")] == [
        "w0",
        "w1",
        "w2",
        "w3",
    ]
    (opened,) = [e for e in episodes if not e.get("skipped")]
    assert (opened["monitor"], opened["profile"]) == ("TargetDown", "triage")
    _, episodes = advance(state, down, routes=routes)
    assert episodes == []  # each skipped key stays open until it recovers


@pytest.mark.parametrize("gate", ["hold", "muted"])
def test_a_hold_or_the_reboot_mute_defers_the_episode_until_it_lifts(gate) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    state, _ = advance({}, {})
    state, _ = advance(state, DOWN, hold=gate == "hold", muted=gate == "muted")
    state, episodes = advance(state, DOWN, hold=gate == "hold", muted=gate == "muted")
    assert episodes == []
    _, episodes = advance(state, DOWN)
    assert len(episodes) == 1


@pytest.mark.parametrize(
    "key",
    [
        "alert:KubePodCrashLooping:",
        "alert:TargetDown:Registry GC (daniel-box)",
        "alert:" + "VeryLongAlertName" * 6 + ":sonarr",
        "storm",
    ],
)
def test_every_episode_id_is_one_the_runner_and_its_rule_accept(key) -> None:
    episode_id = poll.episode_id(key, T0)
    assert run.EPISODE_ID.match(episode_id), episode_id
    assert episode_id.startswith("20261015t1830-")


def test_down_keys_skip_the_deploy_hold_and_key_alerts_by_service() -> None:
    alerts = [
        {"metric": {"alertname": "DeployHoldActive"}},
        {
            "metric": {
                "alertname": "TargetDown",
                "service": "sonarr",
                "severity": "critical",
            }
        },
        {"metric": {"alertname": "RegistryGc"}},
    ]
    down = poll.down_keys(alerts)
    assert set(down) == {"alert:TargetDown:sonarr", "alert:RegistryGc:"}


@pytest.mark.parametrize(
    ("service", "profile"),
    [("sonarr", "triage"), ("wg-easy", None), ("radarr", "repair")],
)
def test_a_service_route_wins_over_its_alert_and_none_opens_nothing(
    service, profile
) -> None:
    routes = {
        "ProbeFailed": "triage",
        "ProbeFailed:wg-easy": "none",
        "ProbeFailed:radarr": "repair",
    }
    entry = {"monitor": "ProbeFailed", "service": service}
    assert poll.route(entry, routes) == profile


REBOOT = {
    "REBOOT_WEEKDAY": "0",
    "REBOOT_HOUR": "7",
    "REBOOT_MINUTE": "30",
    "REBOOT_BEFORE_MIN": "5",
    "REBOOT_GRACE_MIN": "45",
}


@pytest.mark.parametrize(
    ("when", "muted"),
    [
        (
            datetime(2026, 10, 18, 7, 24, tzinfo=timezone.utc),
            False,
        ),  # Sunday, before the lead
        (datetime(2026, 10, 18, 7, 25, tzinfo=timezone.utc), True),
        (datetime(2026, 10, 18, 8, 15, tzinfo=timezone.utc), True),
        (datetime(2026, 10, 18, 8, 16, tzinfo=timezone.utc), False),
        (datetime(2026, 10, 17, 7, 30, tzinfo=timezone.utc), False),  # Saturday
    ],
)
def test_the_reboot_window_spans_the_lead_and_the_grace(when, muted) -> None:
    now = when.timestamp()
    assert poll.in_reboot_window(REBOOT, now) is muted


# The falls the `main` tests route unless their config says otherwise.
ROUTED = ("Memory", "a", "b", "c")


def _config(tmp_path, mode: str, extra: str = "") -> str:
    state = tmp_path / "state"
    (state / "inbox").mkdir(parents=True)
    path = tmp_path / "poll.cfg"
    path.write_text(
        f"STATE_DIR={state}\nPOLL_MODE={mode}\n"
        "PROM_URLS=http://loopback http://cluster-ip\nPOLL_STREAK=1\n"
        f"POLL_ROUTES={json.dumps(dict.fromkeys(ROUTED, 'triage'))}\n"
        "RESTART_SERVICES=[]\n" + extra
    )
    return str(path)


HEALTHY = {poll.PROM_AGE_QUERY: [{"value": [T0, "86400"]}]}


def _reads(*alerts_by_poll, **answers):
    """A `read` seam answering each poll's `ALERTS` query in turn, with a healthy Prometheus."""
    polls = iter(alerts_by_poll)
    fixed = {**HEALTHY, **answers}

    def read(base, query, refusal_expected=False):
        return next(polls) if query == poll.ALERTS_QUERY else fixed[query]

    return read


def _run(config, read, started):
    return poll.main(
        ["claude_triage_poll.py"], config, read, started.append, lambda: T0
    )


def _fall(*names, severity="critical"):
    return [
        {"metric": {"alertname": n, "severity": severity}, "value": [T0, "1"]}
        for n in names
    ]


@pytest.mark.parametrize("mode", ["armed", "shadow"])
@pytest.mark.parametrize(
    "routes", ['{"Memory": "triage"}', '{"RegistryGc": "none"}', "RegistryGc=triage"]
)
def test_an_unrouted_fall_starts_nothing_and_shadow_records_it_skipped(
    tmp_path, mode, routes
) -> None:
    """A table that is not JSON routes nothing, so it holds the fall back too."""
    config = _config(tmp_path, mode, f"POLL_ROUTES={routes}\n")
    started = []
    read = _reads([], _fall("RegistryGc", severity="critical"))
    assert _run(config, read, started) == 0  # the baseline
    assert _run(config, read, started) == 0
    shadow = tmp_path / "state" / "shadow.jsonl"
    assert started == []
    assert list((tmp_path / "state" / "inbox").iterdir()) == []
    if mode == "armed":
        assert not shadow.exists()
    else:
        (line,) = shadow.read_text().splitlines()
        assert json.loads(line)["skipped"] == "unrouted"


@pytest.mark.parametrize("mode", ["armed", "shadow"])
def test_a_routed_warning_fall_opens_with_its_profile(tmp_path, mode) -> None:
    config = _config(tmp_path, mode, 'POLL_ROUTES={"RegistryGc": "triage"}\n')
    started = []
    read = _reads([], _fall("RegistryGc", severity="warning"))
    assert _run(config, read, started) == 0  # the baseline
    assert _run(config, read, started) == 0
    if mode == "armed":
        assert started == ["20261015t1830-alert-registrygc"]
        inbox = tmp_path / "state" / "inbox"
        episode = json.loads((inbox / f"{started[0]}.json").read_text())
    else:
        (line,) = (tmp_path / "state" / "shadow.jsonl").read_text().splitlines()
        episode = json.loads(line)
    assert "skipped" not in episode
    assert episode["profile"] == "triage"


@pytest.mark.parametrize("mode", ["armed", "shadow"])
def test_armed_mode_starts_a_run_and_shadow_mode_only_logs_it(tmp_path, mode) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = _config(tmp_path, mode)
    started = []
    read = _reads([], _fall("Memory"))
    assert _run(config, read, started) == 0  # the baseline
    assert _run(config, read, started) == 0
    shadow = tmp_path / "state" / "shadow.jsonl"
    inbox = tmp_path / "state" / "inbox"
    if mode == "armed":
        assert started == ["20261015t1830-alert-memory"]
        queued = json.loads((inbox / f"{started[0]}.json").read_text())
        assert queued["monitor"] == "Memory"
        assert not shadow.exists()
    else:
        assert started == []
        assert list(inbox.iterdir()) == []
        (line,) = shadow.read_text().splitlines()
        assert json.loads(line)["monitor"] == "Memory"


def test_queued_episodes_start_one_at_a_time_as_the_lock_frees(tmp_path) -> None:
    """Three falls in one poll: a busy lock must leave them queued, not exit them 75."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = _config(tmp_path, "armed")
    falls = _fall("a", "b", "c")
    started = []
    read = _reads([], falls, falls, falls, falls, falls)
    _run(config, read, started)  # the baseline
    with open(tmp_path / "state" / "run.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        _run(config, read, started)
        assert started == []  # a run holds the lock: all three wait in the inbox
    inbox = tmp_path / "state" / "inbox"
    for _ in range(3):
        _run(config, read, started)
        (inbox / f"{started[-1]}.json").unlink()  # the runner finished it
    assert [s.rsplit("-", 1)[1] for s in started] == ["a", "b", "c"]
    _run(config, read, started)
    assert len(started) == 3


def test_a_queued_episode_whose_run_crashed_is_not_started_again(tmp_path) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = _config(tmp_path, "armed")
    started = []
    memory = _fall("Memory")
    read = _reads([], memory, memory, memory)
    _run(config, read, started)
    _run(config, read, started)
    # The run crashed: the lock is free and its episode is still queued.
    _run(config, read, started)
    _run(config, read, started)
    assert len(started) == 1


def test_a_kuma_key_in_the_saved_state_is_dropped_without_an_episode(tmp_path) -> None:
    """Nothing can recover a `kuma:` key now, so it must not stay open for good (B-10)."""
    config = _config(tmp_path, "armed")
    stale = {"since": T0, "open": True, "streak": 2}
    (tmp_path / "state" / "poll-state.json").write_text(
        json.dumps({"baseline": True, "keys": {"kuma:Memory": stale}})
    )
    started = []
    assert _run(config, _reads([]), started) == 0
    state = json.loads((tmp_path / "state" / "poll-state.json").read_text())
    assert state["keys"] == {}
    assert started == []
    assert list((tmp_path / "state" / "inbox").iterdir()) == []


def test_alerts_after_a_prometheus_restart_are_not_new_falls() -> None:
    alert = {
        "alert:TargetDown:sonarr": {"source": "alertmanager", "monitor": "TargetDown"}
    }
    state, _ = advance({}, alert)
    state, _ = advance(state, {}, unknown={"alert"})  # Prometheus just restarted
    assert "alert:TargetDown:sonarr" in state["keys"]
    _, episodes = advance(state, alert)
    assert episodes == []


def test_the_baseline_waits_for_a_poll_that_can_judge_every_source() -> None:
    state, _ = advance({}, {}, unknown={"alert"})
    assert state == {}
    state, episodes = advance(state, DOWN)
    assert episodes == []  # this poll is the baseline


@pytest.mark.parametrize(
    ("age", "unknown"),
    [("86400", set()), ("300", {"alert"}), (None, {"alert"})],
)
def test_the_alerts_are_unknown_while_prometheus_is_missing_or_just_restarted(
    age, unknown
) -> None:
    found = {"prom_age": [] if age is None else [{"value": [T0, age]}]}
    assert poll.unknown_sources(found) == unknown


def test_off_mode_reads_nothing(tmp_path) -> None:
    def read(base, query, refusal_expected=False):
        raise AssertionError("off mode read Prometheus")

    assert _run(_config(tmp_path, "off"), read, []) == 0
    assert not (tmp_path / "state" / "poll-state.json").exists()


def test_the_poller_falls_back_to_the_cluster_ip_when_loopback_fails(tmp_path) -> None:
    asked = []
    healthy = _reads([])

    def read(base, query, refusal_expected=False):
        asked.append((base, refusal_expected))
        return None if base == "http://loopback" else healthy(base, query)

    assert _run(_config(tmp_path, "armed"), read, []) == 0
    # Only the URL with a fallback behind it may swallow a refusal.
    assert asked[0] == ("http://loopback", True)
    assert set(asked[1:]) == {("http://cluster-ip", False)}
    state = json.loads((tmp_path / "state" / "poll-state.json").read_text())
    assert state["baseline"] is True


def test_the_poller_reads_only_the_alerts_and_prometheus_age(tmp_path) -> None:
    asked = set()
    healthy = _reads([])

    def read(base, query, refusal_expected=False):
        asked.add(query)
        return healthy(base, query)

    assert _run(_config(tmp_path, "armed"), read, []) == 0
    assert asked == {poll.ALERTS_QUERY, poll.PROM_AGE_QUERY}


def test_the_poller_answers_help(capsys) -> None:
    with pytest.raises(SystemExit) as exit_:
        poll.main(["claude_triage_poll.py", "--help"], "/nonexistent")
    assert exit_.value.code == 0
    assert "Poll Prometheus's ALERTS" in capsys.readouterr().out


def test_a_failed_prometheus_read_is_logged_with_its_url_at_warning(
    capsys, monkeypatch
) -> None:
    def refuse(url, timeout):
        raise OSError("connection refused")

    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    assert poll.prom_vector("http://127.0.0.1:9090", "up", urlopen=refuse) is None
    assert capsys.readouterr().out == (
        "claude-triage-poll: Prometheus read failed: connection refused "
        "url=http://127.0.0.1:9090 query=up\n"
    )


@pytest.mark.parametrize("data", [None, {"result": None}], ids=["data", "result"])
def test_a_null_answer_is_a_failed_read(data, capsys, monkeypatch) -> None:
    def answer(url, timeout):
        return io.BytesIO(json.dumps({"status": "success", "data": data}).encode())

    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    assert poll.prom_vector("http://127.0.0.1:9090", "up", urlopen=answer) is None
    assert capsys.readouterr().out.startswith(
        "claude-triage-poll: Prometheus answered without a result: "
    )


def _stdout_as_journal(monkeypatch) -> None:
    """Make `log` see captured stdout as the journal, so it writes the `<n>` priority."""
    st = os.fstat(1)
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")


@pytest.mark.parametrize(
    "cause",
    [
        ConnectionRefusedError(111, "Connection refused"),
        URLError(ConnectionRefusedError(111, "Connection refused")),
    ],
)
def test_a_refusal_with_a_fallback_behind_it_logs_without_a_priority(
    capfd, monkeypatch, cause
) -> None:
    # On the node Prometheus does not run on, loopback refuses every poll.
    def refuse(url, timeout):
        raise cause

    _stdout_as_journal(monkeypatch)
    assert (
        poll.prom_vector(
            "http://127.0.0.1:9090", "up", urlopen=refuse, refusal_expected=True
        )
        is None
    )
    assert capfd.readouterr().out == (
        "claude-triage-poll: Prometheus refused the connection; trying the next URL "
        "url=http://127.0.0.1:9090 query=up\n"
    )


def test_a_timeout_still_warns_with_a_fallback_behind_it(capfd, monkeypatch) -> None:
    # Only a refusal is the expected answer; a hung loopback Prometheus still warns.
    def hang(url, timeout):
        raise URLError(TimeoutError("timed out"))

    _stdout_as_journal(monkeypatch)
    poll.prom_vector("http://127.0.0.1:9090", "up", urlopen=hang, refusal_expected=True)
    assert capfd.readouterr().out.startswith(
        "<4>claude-triage-poll: Prometheus read failed"
    )
