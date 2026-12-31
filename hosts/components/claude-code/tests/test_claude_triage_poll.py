"""Behaviour of the poller that claude-triage-poll.timer runs every two minutes.

Each test drives `step` or `main` through its seams: no Prometheus, no systemctl.
"""

import fcntl
import io
import json
from datetime import datetime, timezone

import claude_triage_poll as poll
import claude_triage_run as run
import pytest
from _triage_poll_world import T0, falls, poll_once, reads, write_config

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


def on_radio(*monitors: str) -> dict:
    return {
        f"alert:{m}:zigbee2mqtt": {"monitor": m, "service": "zigbee2mqtt"}
        for m in monitors
    }


def opened(episodes: list[dict]) -> list[str]:
    return [e["monitor"] for e in episodes if not e.get("skipped")]


@pytest.mark.parametrize("apart", [False, True], ids=["same-poll", "later-poll"])
def test_a_second_alert_on_a_service_being_diagnosed_opens_no_run(apart) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    both = on_radio("CrashLooping", "ProbeFailed")
    first = on_radio("CrashLooping") if apart else both
    state, _ = advance({}, {})
    state, _ = advance(state, first)
    state, episodes = advance(state, first)
    assert opened(episodes) == ["CrashLooping"]
    if apart:
        state, _ = advance(state, both)
        state, episodes = advance(state, both)
    assert [e["monitor"] for e in episodes if e.get("skipped") == "covered"] == [
        "ProbeFailed"
    ]
    # Once the diagnosed alert recovers, the next fall on the service opens a run.
    third = on_radio("ProbeFailed", "ZeroAvailable")
    state, _ = advance(state, third)
    _, episodes = advance(state, third)
    assert opened(episodes) == ["ZeroAvailable"]


@pytest.mark.parametrize("seen", ["skipped", "baseline"])
def test_an_alert_that_opened_no_run_covers_nothing(seen) -> None:
    routes = {"ProbeFailed": "triage"}
    first = on_radio("CrashLooping")
    state, _ = advance({}, first if seen == "baseline" else {}, routes=routes)
    state, _ = advance(state, first, routes=routes)
    state, _ = advance(state, first, routes=routes)
    both = first | on_radio("ProbeFailed")
    state, _ = advance(state, both, routes=routes)
    _, episodes = advance(state, both, routes=routes)
    assert opened(episodes) == ["ProbeFailed"]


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


@pytest.mark.parametrize("mode", ["armed", "shadow"])
@pytest.mark.parametrize(
    "routes", ['{"Memory": "triage"}', '{"RegistryGc": "none"}', "RegistryGc=triage"]
)
def test_an_unrouted_fall_starts_nothing_and_shadow_records_it_skipped(
    tmp_path, mode, routes
) -> None:
    """A table that is not JSON routes nothing, so it holds the fall back too."""
    config = write_config(tmp_path, mode, routes)
    started = []
    read = reads([], falls("RegistryGc"))
    assert poll_once(config, read, started) == 0  # the baseline
    assert poll_once(config, read, started) == 0
    shadow = tmp_path / "state" / "shadow.jsonl"
    assert started == []
    assert list((tmp_path / "state" / "inbox").iterdir()) == []
    if mode == "armed":
        assert not shadow.exists()
    else:
        (line,) = shadow.read_text().splitlines()
        assert json.loads(line)["skipped"] == "unrouted"


@pytest.mark.parametrize("mode", ["armed", "shadow"])
def test_armed_mode_starts_a_run_and_shadow_mode_only_logs_it(tmp_path, mode) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = write_config(tmp_path, mode)
    started = []
    read = reads([], falls("Memory"))
    assert poll_once(config, read, started) == 0  # the baseline
    assert poll_once(config, read, started) == 0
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


@pytest.mark.parametrize("gate", ["hold", "muted"])
def test_a_firing_hold_alert_or_the_reboot_window_starts_no_run(tmp_path, gate) -> None:
    config = write_config(tmp_path)
    alerts = falls("Memory")
    if gate == "hold":
        alerts += falls("DeployHoldActive")
    else:
        window = REBOOT | {"REBOOT_WEEKDAY": "4", "REBOOT_HOUR": "18"}  # T0's own
        with open(config, "a") as f:
            f.writelines(f"{key}={value}\n" for key, value in window.items())
    started = []
    read = reads([], alerts)
    assert poll_once(config, read, started) == 0  # the baseline
    assert poll_once(config, read, started) == 0
    assert started == []
    assert list((tmp_path / "state" / "inbox").iterdir()) == []


def test_queued_episodes_start_one_at_a_time_as_the_lock_frees(tmp_path) -> None:
    """Three falls in one poll: a busy lock must leave them queued, not exit them 75."""
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    routes = json.dumps(dict.fromkeys("abc", "triage"))
    config = write_config(tmp_path, routes=routes)
    three = falls("a", "b", "c")
    started = []
    read = reads([], *[three] * 5)
    poll_once(config, read, started)  # the baseline
    with open(tmp_path / "state" / "run.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        poll_once(config, read, started)
        assert started == []  # a run holds the lock: all three wait in the inbox
    inbox = tmp_path / "state" / "inbox"
    for _ in range(3):
        poll_once(config, read, started)
        (inbox / f"{started[-1]}.json").unlink()  # the runner finished it
    assert [s.rsplit("-", 1)[1] for s in started] == ["a", "b", "c"]
    poll_once(config, read, started)
    assert len(started) == 3


def test_a_queued_episode_whose_run_crashed_is_not_started_again(tmp_path) -> None:
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    config = write_config(tmp_path, "armed")
    started = []
    memory = falls("Memory")
    read = reads([], memory, memory, memory)
    poll_once(config, read, started)
    poll_once(config, read, started)
    # The run crashed: the lock is free and its episode is still queued.
    poll_once(config, read, started)
    poll_once(config, read, started)
    assert len(started) == 1


def test_an_episode_whose_start_systemd_refused_is_started_by_the_next_poll(
    tmp_path,
) -> None:
    config = write_config(tmp_path, "armed")
    started = []
    memory = falls("Memory")
    read = reads([], memory, memory, memory)
    poll_once(config, read, started)
    assert poll_once(config, read, started, accept=False) == 1
    assert poll_once(config, read, started) == 0
    assert poll_once(config, read, started) == 0
    assert started == ["20261015t1830-alert-memory"] * 2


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

    assert poll_once(write_config(tmp_path, "off"), read, []) == 0
    assert not (tmp_path / "state" / "poll-state.json").exists()


def test_the_poller_falls_back_to_the_cluster_ip_when_loopback_fails(tmp_path) -> None:
    asked = []
    healthy = reads([])

    def read(base, query, refusal_expected=False):
        asked.append((base, refusal_expected))
        return None if base == "http://loopback" else healthy(base, query)

    assert poll_once(write_config(tmp_path, "armed"), read, []) == 0
    # Only the URL with a fallback behind it may swallow a refusal.
    assert asked[0] == ("http://loopback", True)
    assert set(asked[1:]) == {("http://cluster-ip", False)}
    state = json.loads((tmp_path / "state" / "poll-state.json").read_text())
    assert state["baseline"] is True


@pytest.mark.parametrize(
    "answer, said",
    [
        (OSError("connection refused"), "Prometheus read failed: connection refused"),
        ({"data": None}, "Prometheus answered without a result: "),
        ({"data": {"result": None}}, "Prometheus answered without a result: "),
    ],
    ids=["refused", "null-data", "null-result"],
)
def test_a_refused_or_null_answer_is_a_failed_read(
    answer, said, capsys, monkeypatch
) -> None:
    """An empty list would close every episode."""

    def urlopen(url, timeout):
        if isinstance(answer, OSError):
            raise answer
        return io.BytesIO(json.dumps({"status": "success", **answer}).encode())

    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    assert poll.prom_vector("http://127.0.0.1:9090", "up", urlopen=urlopen) is None
    assert capsys.readouterr().out.startswith(f"claude-triage-poll: {said}")
