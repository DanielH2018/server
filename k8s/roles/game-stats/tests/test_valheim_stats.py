import os
import subprocess
import sys

import valheim_stats as stats

# Real shape of a line as it reaches Loki: the image wraps each in a supervisord prefix, so this
# parser cannot anchor at ^.
PREFIX = "Aug 13 16:53:42 supervisord: valheim-server "


def prefixed(msg):
    return PREFIX + msg


def test_parse_spawn():
    line = prefixed("Got character ZDOID from Testvazz : 954855457:113")
    assert stats.parse_line(line) == ("spawn", "Testvazz")


def test_parse_death_is_the_zero_zero_sentinel():
    line = prefixed("Got character ZDOID from Testvazz : 0:0")
    assert stats.parse_line(line) == ("death", "Testvazz")


def test_parse_connect():
    line = prefixed("Got handshake from client 76561198108936133")
    assert stats.parse_line(line) == ("connect", "76561198108936133")


def test_parse_disconnect():
    line = prefixed("Closing socket 76561198108936133")
    assert stats.parse_line(line) == ("disconnect", "76561198108936133")


def test_parse_restart_on_world_load():
    # Verbatim from this server's log.
    line = prefixed(
        "10/17/2026 05:10:18: ZNet.LoadWorld: Midgard (Midgard), save number 1750"
    )
    assert stats.parse_line(line) == ("restart", None)


def test_parse_restart_on_shutdown():
    line = prefixed("10/17/2026 05:10:00: Game - OnApplicationQuit")
    assert stats.parse_line(line) == ("restart", None)


def test_parse_heartbeat():
    # Verbatim from this server's log, double space included.
    line = prefixed("08/13/2026 16:03:42:  Connections 0 ZDOS:157103  sent:0 recv:0")
    assert stats.parse_line(line) == ("heartbeat", 0)


def test_parse_name_with_spaces():
    line = prefixed("Got character ZDOID from Big Boss : 954855457:113")
    assert stats.parse_line(line) == ("spawn", "Big Boss")


def test_parse_works_without_the_supervisord_prefix():
    """Bare lines must still parse — the prefix is the image's, not the protocol's."""
    assert stats.parse_line("Got character ZDOID from Solo : 0:0") == ("death", "Solo")


def test_parse_noise_returns_none():
    for msg in (
        "Failed to place all TarPit2, placed 18 out of 100",
        "Unloading 2 unused Assets to reduce memory usage.",
        "Registering lobby",
        "Opened Steam server",
        "",
    ):
        assert stats.parse_line(prefixed(msg)) is None, msg


def test_negative_zdo_id_is_a_spawn_not_a_death():
    """Only the exact 0:0 pair is death; a negative id is a normal character."""
    line = prefixed("Got character ZDOID from Testvazz : -954855457:113")
    assert stats.parse_line(line) == ("spawn", "Testvazz")


def test_unmatched_detector_flags_a_reworded_zdoid_line():
    assert stats.is_unparsed_player_line("Got character ZDOID from Bob") is True


def test_unmatched_detector_ignores_lines_that_parsed():
    line = prefixed("Got character ZDOID from Testvazz : 0:0")
    assert stats.is_unparsed_player_line(line) is False


def test_unmatched_detector_ignores_ordinary_noise():
    assert stats.is_unparsed_player_line(prefixed("Registering lobby")) is False


def _connected(st, steam_id, name, ts):
    st.apply("connect", steam_id, ts)
    st.apply("spawn", name, ts)


def test_session_playtime_accrues_between_spawn_and_disconnect():
    st = stats.StatsState()
    _connected(st, "7656119", "Bob", 1000.0)
    st.apply("disconnect", "7656119", 1060.0)
    assert st.players["Bob"]["total_playtime"] == 60.0
    assert st.players["Bob"]["sessions"] == 1


def test_respawn_after_death_does_not_start_a_second_session():
    """The spawn line fires again on respawn — the trap this guards."""
    st = stats.StatsState()
    _connected(st, "7656119", "Bob", 1000.0)
    st.apply("death", "Bob", 1030.0)
    st.apply("spawn", "Bob", 1040.0)  # respawn
    st.apply("disconnect", "7656119", 1100.0)
    assert st.players["Bob"]["sessions"] == 1
    assert st.players["Bob"]["deaths"] == 1
    assert st.players["Bob"]["total_playtime"] == 100.0


def test_death_does_not_interrupt_playtime():
    st = stats.StatsState()
    _connected(st, "7656119", "Bob", 0.0)
    st.apply("death", "Bob", 10.0)
    assert st.players["Bob"]["open_start"] == 0.0
    assert st.online_count() == 1


def test_disconnect_resolves_the_name_via_the_steamid_map():
    st = stats.StatsState()
    _connected(st, "76561198108936133", "Bob", 100.0)
    st.apply("disconnect", "76561198108936133", 200.0)
    assert st.players["Bob"]["open_start"] is None
    assert st.online_count() == 0


def test_disconnect_for_an_unknown_steamid_is_ignored():
    """A disconnect whose handshake predates our cursor must not corrupt anyone."""
    st = stats.StatsState()
    _connected(st, "111", "Bob", 100.0)
    st.apply("disconnect", "999", 200.0)
    assert st.online_count() == 1


def test_restart_closes_every_open_session():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    _connected(st, "222", "Ann", 0.0)
    st.apply("heartbeat", 2, 50.0)
    st.apply("restart", None, 55.0)
    assert st.online_count() == 0
    assert st.players["Bob"]["total_playtime"] == 50.0
    assert st.players["Ann"]["total_playtime"] == 50.0


def test_heartbeat_of_zero_closes_a_session_whose_disconnect_was_missed():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    st.apply("heartbeat", 1, 600.0)
    st.apply("heartbeat", 0, 1200.0)
    assert st.online_count() == 0
    assert st.players["Bob"]["sessions"] == 1
    assert st.players["Bob"]["total_playtime"] == 600.0


def test_heartbeat_covering_every_session_marks_each_one_present():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    _connected(st, "222", "Ann", 0.0)
    st.apply("heartbeat", 2, 600.0)
    assert st.online_count() == 2
    st.apply("heartbeat", 0, 1200.0)
    assert st.players["Bob"]["total_playtime"] == 600.0
    assert st.players["Ann"]["total_playtime"] == 600.0


def test_a_partial_heartbeat_closes_no_one_and_caps_the_gauge():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    st.apply("heartbeat", 1, 600.0)
    _connected(st, "222", "Ann", 1000.0)
    st.apply("heartbeat", 1, 1200.0)
    assert st.players["Bob"]["open_start"] == 0.0
    assert st.players["Ann"]["open_start"] == 1000.0
    assert st.online_count() == 1
    assert "valheim_players_online 1" in stats.render_metrics(st, 1300.0)


def test_a_live_players_hours_never_land_on_a_stale_session():
    """Ann joined first and never died, so she holds the oldest event, yet is live."""
    st = stats.StatsState()
    _connected(st, "111", "Ann", 0.0)
    st.apply("heartbeat", 1, 600.0)
    _connected(st, "222", "Bob", 3600.0)
    st.apply("heartbeat", 2, 4200.0)
    st.apply("heartbeat", 1, 7800.0)  # Bob's Closing socket was missed
    st.apply("heartbeat", 1, 9000.0)
    assert st.playtime("Bob", 9500.0) == 600.0
    st.apply("disconnect", "111", 10000.0)
    st.apply("heartbeat", 0, 10200.0)
    assert st.players["Ann"]["total_playtime"] == 10000.0
    assert st.players["Bob"]["total_playtime"] == 600.0


def test_a_partial_heartbeat_does_not_lower_the_live_players_counter():
    st = stats.StatsState()
    _connected(st, "111", "Ann", 0.0)
    _connected(st, "222", "Bob", 3600.0)
    st.apply("heartbeat", 2, 4200.0)
    before = st.playtime("Ann", 7700.0)
    st.apply("heartbeat", 1, 7800.0)
    assert st.playtime("Ann", 7900.0) >= before
    st.apply("disconnect", "111", 10000.0)
    assert st.players["Ann"]["total_playtime"] == 10000.0


def test_another_players_presence_is_not_banked_on_a_stale_session():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    _connected(st, "222", "Ann", 10.0)
    st.apply("heartbeat", 2, 600.0)
    st.apply("heartbeat", 1, 1200.0)
    st.apply("heartbeat", 1, 1800.0)
    st.apply("heartbeat", 0, 20 * 86400.0)
    assert st.players["Bob"]["total_playtime"] == 600.0


def test_a_stale_session_banks_only_its_observed_time():
    """A session stuck open for weeks must not turn the weeks into playtime."""
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    st.apply("death", "Bob", 300.0)
    st.apply("heartbeat", 0, 21 * 86400.0)
    assert st.players["Bob"]["total_playtime"] == 300.0
    assert st.playtime("Bob", 22 * 86400.0) == 300.0


def test_two_players_bind_to_their_own_steamids():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    _connected(st, "222", "Ann", 10.0)
    st.apply("disconnect", "111", 100.0)
    assert st.players["Bob"]["open_start"] is None
    assert st.players["Ann"]["open_start"] == 10.0


def test_deaths_are_counted_for_a_player_never_seen_spawning():
    """Deaths key off the name directly, so they survive a missed handshake."""
    st = stats.StatsState()
    st.apply("death", "Ghost", 5.0)
    assert st.players["Ghost"]["deaths"] == 1


def test_heartbeat_records_the_servers_own_connection_count():
    st = stats.StatsState()
    st.apply("heartbeat", 3, 10.0)
    assert st.connections == 3


def test_playtime_includes_the_open_session():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 100.0)
    assert st.playtime("Bob", 160.0) == 60.0


def test_render_metrics_emits_deaths_and_online():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    st.apply("death", "Bob", 10.0)
    st.apply("heartbeat", 1, 10.0)
    out = stats.render_metrics(st, 100.0)
    assert 'valheim_player_deaths_total{player="Bob"} 1' in out
    assert "valheim_deaths_total 1" in out
    assert "valheim_players_online 1" in out
    assert "valheim_connections 1" in out
    assert 'valheim_player_playtime_seconds_total{player="Bob"} 100' in out


def test_render_metrics_escapes_quotes_in_player_names():
    st = stats.StatsState()
    st.apply("death", 'He said "hi"', 1.0)
    out = stats.render_metrics(st, 2.0)
    assert 'player="He said \\"hi\\""' in out


def test_apply_entries_counts_unmatched_and_skips_heartbeat_events():
    st = stats.StatsState()
    entries = [
        (1_000_000_000, prefixed("Got character ZDOID from Bob : 1:1")),
        (2_000_000_000, prefixed("Connections 1 ZDOS:5  sent:0 recv:0")),
        (3_000_000_000, "Got character ZDOID from Bob"),  # reworded -> unmatched
    ]
    events, max_ts = stats.apply_entries(st, entries)
    assert max_ts == 3_000_000_000
    assert st.unmatched == 1
    assert [e[2] for e in events] == ["spawn"]


def test_store_round_trips_deaths_and_the_steamid_map(tmp_path):
    db = str(tmp_path / "s.db")
    with stats.Store(db) as store:
        st = stats.StatsState()
        _connected(st, "76561198108936133", "Bob", 100.0)
        st.apply("death", "Bob", 110.0)
        store.save(st, 12345)

    with stats.Store(db) as store:
        reloaded = store.load_state()
        assert reloaded.players["Bob"]["deaths"] == 1
        assert reloaded.players["Bob"]["open_start"] == 100.0
        assert reloaded.steam_to_name["76561198108936133"] == "Bob"
        assert store.get_cursor() == 12345


def test_a_disconnect_after_a_restart_of_this_service_still_resolves(tmp_path):
    """The steam->name map is persisted precisely so a mid-session restart is safe."""
    db = str(tmp_path / "s.db")
    with stats.Store(db) as store:
        st = stats.StatsState()
        _connected(st, "111", "Bob", 100.0)
        store.save(st, 1)

    with stats.Store(db) as store:
        revived = store.load_state()
    revived.apply("disconnect", "111", 200.0)
    assert revived.players["Bob"]["sessions"] == 1
    assert revived.players["Bob"]["total_playtime"] == 100.0


def test_heartbeat_evidence_survives_a_restart_of_this_service(tmp_path):
    db = str(tmp_path / "s.db")
    with stats.Store(db) as store:
        st = stats.StatsState()
        _connected(st, "111", "Bob", 100.0)
        st.apply("heartbeat", 1, 10_900.0)
        store.save(st, 1)

    with stats.Store(db) as store:
        revived = store.load_state()
    revived.apply("restart", None, 11_000.0)
    assert revived.players["Bob"]["total_playtime"] == 10_800.0


def test_main_requires_the_metrics_port_from_the_deployment():
    """The port is the containers_list metrics item's, passed in by the Deployment."""
    env = {k: v for k, v in os.environ.items() if k not in ("METRICS_PORT", "DB_PATH")}
    result = subprocess.run(
        [sys.executable, stats.__file__],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "KeyError: 'METRICS_PORT'" in result.stderr


def test_a_handshake_dropped_before_spawning_binds_no_one():
    st = stats.StatsState()
    st.apply("connect", "111", 0.0)
    st.apply("disconnect", "111", 12.0)
    st.apply("spawn", "Bob", 100.0)
    assert "111" not in st.steam_to_name
