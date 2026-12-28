import pytest
import valheim_stats as stats

# Real shape of a line as it reaches Loki: the image wraps each in a supervisord prefix, so this
# parser cannot anchor at ^.
PREFIX = "Aug 13 16:53:42 supervisord: valheim-server "


def prefixed(msg):
    return PREFIX + msg


@pytest.mark.parametrize(
    ("line", "event"),
    [
        pytest.param(
            "Got character ZDOID from Testvazz : 954855457:113",
            ("spawn", "Testvazz"),
            id="spawn",
        ),
        pytest.param(
            "Got character ZDOID from Testvazz : 0:0",
            ("death", "Testvazz"),
            id="0:0 is a death",
        ),
        pytest.param(
            "Got character ZDOID from Testvazz : -954855457:113",
            ("spawn", "Testvazz"),
            id="a negative id is a spawn",
        ),
        pytest.param(
            "Got character ZDOID from Big Boss : 954855457:113",
            ("spawn", "Big Boss"),
            id="a name with a space",
        ),
        pytest.param(
            "Got handshake from client 76561198108936133",
            ("connect", "76561198108936133"),
            id="connect",
        ),
        pytest.param(
            "Closing socket 76561198108936133",
            ("disconnect", "76561198108936133"),
            id="disconnect",
        ),
        # The world load and the heartbeat are verbatim from this server's log.
        pytest.param(
            "10/17/2026 05:10:18: ZNet.LoadWorld: Midgard (Midgard), save number 1750",
            ("restart", None),
            id="a world load is a restart",
        ),
        pytest.param(
            "10/17/2026 05:10:00: Game - OnApplicationQuit",
            ("restart", None),
            id="a shutdown is a restart",
        ),
        pytest.param(
            "08/13/2026 16:03:42:  Connections 0 ZDOS:157103  sent:0 recv:0",
            ("heartbeat", 0),
            id="heartbeat",
        ),
        pytest.param(
            "Failed to place all TarPit2, placed 18 out of 100",
            None,
            id="world generation is noise",
        ),
        pytest.param(
            "Unloading 2 unused Assets to reduce memory usage.",
            None,
            id="an asset unload is noise",
        ),
        pytest.param("Registering lobby", None, id="a lobby registration is noise"),
        pytest.param("Opened Steam server", None, id="the Steam server start is noise"),
        pytest.param("", None, id="an empty line is noise"),
    ],
)
def test_parse_line_classifies_each_console_line(
    line: str, event: tuple[str, str | int | None] | None
):
    """The prefix is the image's, not the protocol's, so the bare line parses the same."""
    assert stats.parse_line(prefixed(line)) == event
    assert stats.parse_line(line) == event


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


def test_restart_closes_every_open_session():
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    _connected(st, "222", "Ann", 0.0)
    st.apply("heartbeat", 2, 50.0)
    st.apply("restart", None, 55.0)
    assert st.online_count() == 0
    assert st.players["Bob"]["total_playtime"] == 50.0
    assert st.players["Ann"]["total_playtime"] == 50.0


@pytest.mark.parametrize(
    ("kind", "value"), [("heartbeat", 1), ("death", "Bob")], ids=["heartbeat", "death"]
)
def test_heartbeat_of_zero_closes_a_missed_disconnect_at_the_players_last_evidence(
    kind: str, value: str | int
):
    """A session stuck open for weeks must not turn the weeks into playtime."""
    st = stats.StatsState()
    _connected(st, "111", "Bob", 0.0)
    st.apply(kind, value, 600.0)
    st.apply("heartbeat", 0, 21 * 86400.0)
    assert st.online_count() == 0
    assert st.players["Bob"]["sessions"] == 1
    assert st.players["Bob"]["total_playtime"] == 600.0
    assert st.playtime("Bob", 22 * 86400.0) == 600.0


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


def test_a_player_never_seen_spawning_counts_deaths_under_an_escaped_name():
    st = stats.StatsState()
    st.apply("death", 'He said "hi"', 1.0)
    out = stats.render_metrics(st, 2.0)
    assert 'valheim_player_deaths_total{player="He said \\"hi\\""} 1' in out


def test_apply_entries_counts_unmatched_and_skips_heartbeat_events():
    st = stats.StatsState()
    entries = [
        (1_000_000_000, prefixed("Got character ZDOID from Bob : 1:1")),
        (2_000_000_000, prefixed("Connections 1 ZDOS:5  sent:0 recv:0")),
        (3_000_000_000, "Got character ZDOID from Bob"),  # reworded -> unmatched
        (4_000_000_000, prefixed("Registering lobby")),
    ]
    events, max_ts = stats.apply_entries(st, entries)
    assert max_ts == 4_000_000_000
    assert st.unmatched == 1
    assert [e[2] for e in events] == ["spawn"]


def test_a_restart_of_this_service_keeps_every_player_field_and_the_steamid_map(
    tmp_path,
):
    db = str(tmp_path / "s.db")
    st = stats.StatsState()
    _connected(st, "76561198108936133", "Bob", 10.0)
    st.apply("disconnect", "76561198108936133", 60.0)
    _connected(st, "76561198108936133", "Bob", 100.0)
    st.apply("death", "Bob", 110.0)
    st.apply("heartbeat", 1, 10_900.0)
    with stats.Store(db) as store:
        store.save(st, 12345)

    with stats.Store(db) as store:
        reloaded = store.load_state()
        assert store.get_cursor() == 12345
    assert reloaded.players == st.players
    assert reloaded.players["Bob"] == {
        "total_playtime": 50.0,
        "sessions": 1,
        "deaths": 1,
        "first_seen": 10.0,
        "last_seen": 10_900.0,
        "open_start": 100.0,
    }
    assert reloaded.steam_to_name == {"76561198108936133": "Bob"}


def test_a_handshake_dropped_before_spawning_binds_no_one():
    st = stats.StatsState()
    st.apply("connect", "111", 0.0)
    st.apply("disconnect", "111", 12.0)
    st.apply("spawn", "Bob", 100.0)
    assert "111" not in st.steam_to_name


def test_a_loaded_session_ticks_only_once_a_line_newer_than_this_start_is_read(
    tmp_path,
):
    db = str(tmp_path / "s.db")
    st = stats.StatsState()
    _connected(st, "76561198108936133", "Bob", 100.0)
    st.apply("heartbeat", 1, 160.0)
    with stats.Store(db) as store:
        store.save(st, 12345)

    with stats.Store(db) as store:
        reloaded = store.load_state(started=900_000.0)

    assert reloaded.playtime("Bob", 900_010.0) == 60.0
    reloaded.apply("death", "Bob", 170.0)  # a line from before the start, read late
    assert reloaded.playtime("Bob", 900_020.0) == 70.0
    reloaded.apply("heartbeat", 1, 900_030.0)
    assert reloaded.playtime("Bob", 900_040.0) == 899_940.0
