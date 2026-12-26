"""Placement is a pure function over (host, cap, held, live_agents) — spec §2.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_placement.py
"""

from pathlib import Path

import pytest

from _fanout_fakes import HOST_KEY, fake_tools, ok
from dev.fanout_lib.placement import (
    READ_COMMAND,
    RESERVATION_BYTES,
    HostReading,
    NoHeadroom,
    headroom,
    parse_reading,
    place,
    slice_read,
)
from dev.fanout_lib.account import AGENT, OWN
from dev.fanout_lib.transport import host_read_command, read_host
from lib.proc_testing import run

GIB = 1024**3


def _r(
    host,
    cap,
    held,
    agents=0,
    plane_cap=None,
    plane_held=0,
    available: float | None = 64 * GIB,
):
    """A reading whose login plane and MemAvailable do not bound it unless a test says so.

    `plane_cap=None` keeps every fleet-only case measuring the fleet arithmetic it was
    written for; the cases below that mean to exercise the plane pass it explicitly. The
    64 GiB MemAvailable does the same for daniel-box's floor.
    """
    return HostReading(
        host, cap, held, plane_cap, plane_held, agents,
        mem_available_bytes=None if available is None else int(available),
    )  # fmt: skip


FLEET_ONLY = "5754224640\n12884901888\n4\n"
BOTH_PLANES = "5754224640\n12884901888\n4952506368\n8589934592\n4\n"
AVAILABLE_KB = "15278380\n"


def test_parse_reading_is_clean_on_the_seven_line_shape():
    r = parse_reading("daniel-box", f"{BOTH_PLANES}{AVAILABLE_KB}{HOST_KEY}\n")
    assert r == HostReading(
        "daniel-box", 12884901888, 5754224640, 8589934592, 4952506368, 4, HOST_KEY,
        mem_available_bytes=15278380 * 1024,
    )  # fmt: skip


def test_parse_reading_reads_max_as_no_cap_and_none_as_no_mem_available():
    r = parse_reading(
        "daniel-server", f"1200918528\nmax\n952242176\nmax\n1\nnone\n{HOST_KEY}\n"
    )
    assert r.cap_bytes is None and r.plane_cap_bytes is None
    assert r.mem_available_bytes is None


def test_parse_reading_is_flagged_on_a_read_that_lost_its_signing_key_line():
    """A host whose key read printed nothing must not parse: the gate fails closed."""
    with pytest.raises(ValueError, match=r"expected 7 lines from the host read"):
        parse_reading("daniel-box", f"{BOTH_PLANES}{AVAILABLE_KB}")


def test_parse_reading_never_puts_the_read_output_in_its_message():
    """user.signingkey can name a PRIVATE key file, so the output stays out of the error."""
    secret = "-----BEGIN OPENSSH PRIVATE KEY-----"
    with pytest.raises(ValueError, match=r"expected 7 lines from the host read") as err:
        parse_reading("daniel-box", f"{BOTH_PLANES}{AVAILABLE_KB}{secret}\nmore\n")
    assert secret not in str(err.value)


def test_parse_reading_is_flagged_on_a_short_or_non_numeric_read():
    with pytest.raises(ValueError, match=r"expected 7 lines from the host read"):
        parse_reading("daniel-box", FLEET_ONLY)
    with pytest.raises(ValueError, match=r"expected 7 lines from the host read"):
        parse_reading("daniel-box", f"{BOTH_PLANES}{HOST_KEY}\n")
    with pytest.raises(ValueError, match=r"expected 7 lines from the host read"):
        parse_reading("daniel-box", "5754224640\n")
    with pytest.raises(ValueError, match=r"invalid literal for int\(\)"):
        parse_reading(
            "daniel-box",
            f"lots\n12884901888\n4952506368\n8589934592\n4\n{AVAILABLE_KB}{HOST_KEY}\n",
        )
    with pytest.raises(ValueError, match=r"invalid literal for int\(\)"):
        parse_reading(
            "daniel-box",
            f"5754224640\n12884901888\n4952506368\nlots\n4\n{AVAILABLE_KB}{HOST_KEY}\n",
        )
    with pytest.raises(ValueError, match=r"invalid literal for int\(\)"):
        parse_reading("daniel-box", f"{BOTH_PLANES}1.5e+07\n{HOST_KEY}\n")


def test_an_uncapped_host_has_no_headroom():
    """A host without the role's drop-in is not a candidate: nothing bounds the agent there."""
    assert headroom(_r("daniel-server", None, 1 * GIB)) is None


def test_a_host_capped_on_only_one_side_is_bounded_by_that_side():
    """`max` on one cgroup does not make the host uncapped — the other still throttles."""
    plane_only = _r("h", None, 20 * GIB, plane_cap=8 * GIB, plane_held=1 * GIB)
    assert headroom(plane_only) == 7 * GIB - RESERVATION_BYTES


def test_headroom_subtracts_current_and_one_reservation():
    assert headroom(_r("h", 12 * GIB, 5 * GIB)) == 7 * GIB - RESERVATION_BYTES


def test_headroom_is_the_smaller_of_the_fleet_and_login_plane_headrooms():
    """The plane binds first at the real caps: 12G fleet over an 8G plane."""
    plane_tighter = _r("h", 12 * GIB, 5 * GIB, plane_cap=8 * GIB, plane_held=6 * GIB)
    assert headroom(plane_tighter) == 2 * GIB - RESERVATION_BYTES
    fleet_tighter = _r("h", 12 * GIB, 11 * GIB, plane_cap=8 * GIB, plane_held=1 * GIB)
    assert headroom(fleet_tighter) == 1 * GIB - RESERVATION_BYTES


def test_places_on_emptier_host():
    readings = [
        _r("daniel-box", 12 * GIB, 9 * GIB),
        _r("daniel-server", 10 * GIB, 2 * GIB),
    ]
    assert place(["a"], readings) == [("a", "daniel-server")]


def test_refuses_when_neither_has_headroom():
    readings = [
        _r("daniel-box", 12 * GIB, 11 * GIB),
        _r("daniel-server", 10 * GIB, 9 * GIB),
    ]
    with pytest.raises(NoHeadroom) as exc:
        place(["a"], readings)
    assert "daniel-box" in str(exc.value) and "daniel-server" in str(exc.value)


def test_the_reservation_sits_between_the_measured_peak_and_2_25_gib():
    """A host with 2.25 GiB free takes a batch; one with 1.75 GiB, under the 1781 MiB anon
    peak the per-batch series recorded, does not."""
    assert place(["a"], [_r("h", 10 * GIB, 7.75 * GIB)]) == [("a", "h")]
    with pytest.raises(NoHeadroom):
        place(["a"], [_r("h", 10 * GIB, 8.25 * GIB)])


def test_the_reservation_is_subtracted_before_the_next_batch():
    """Six batches do not pile onto one host: each placement costs that host a reservation."""
    readings = [
        _r("daniel-box", 12 * GIB, 2 * GIB),
        _r("daniel-server", 10 * GIB, 2 * GIB),
    ]
    placed = place(["a", "b", "c", "d"], readings)
    hosts = [h for _, h in placed]
    assert hosts.count("daniel-box") == 2 and hosts.count("daniel-server") == 2


def test_a_pin_wins_while_it_has_headroom_and_refuses_when_it_does_not():
    readings = [
        _r("daniel-box", 12 * GIB, 9 * GIB),
        _r("daniel-server", 10 * GIB, 1 * GIB),
    ]
    box = {"a": "daniel-box"}
    assert place(["a"], readings, pins=box) == [("a", "daniel-box")]
    with pytest.raises(NoHeadroom):
        place(["a"], [_r("daniel-box", 12 * GIB, 11 * GIB)], pins=box)


def test_a_pinned_batch_goes_to_its_host_beside_an_unpinned_one_that_goes_elsewhere():
    readings = [
        _r("daniel-box", 12 * GIB, 9 * GIB),
        _r("daniel-server", 10 * GIB, 1 * GIB),
    ]
    placed = place(["free", "keyed"], readings, pins={"keyed": "daniel-box"})
    assert placed == [("free", "daniel-server"), ("keyed", "daniel-box")]


def test_a_pinned_batch_takes_its_hosts_last_slot_before_a_free_batch_listed_first():
    readings = [_r("daniel-box", 20 * GIB, 1), _r("daniel-server", 10 * GIB, 1)]
    placed = place(
        ["free", "keyed"],
        readings,
        pins={"keyed": "daniel-box"},
        slots={"daniel-box": 1, "daniel-server": 6},
    )
    assert placed == [("free", "daniel-server"), ("keyed", "daniel-box")]


def test_a_host_with_no_batch_slots_left_is_skipped_for_the_next_host():
    """The roomiest host is at its live-batch cap, so the batch goes to the other one."""
    readings = [_r("daniel-box", 12 * GIB, 1), _r("daniel-server", 6 * GIB, 1)]
    assert place(["1"], readings) == [("1", "daniel-box")]
    slots = {"daniel-box": 0, "daniel-server": 1}
    assert place(["1"], readings, slots=slots) == [("1", "daniel-server")]


def test_slots_are_spent_one_per_placement():
    readings = [_r("daniel-box", 12 * GIB, 1), _r("daniel-server", 12 * GIB, 1)]
    with pytest.raises(NoHeadroom):
        place(["1", "2"], readings, slots={"daniel-box": 0, "daniel-server": 1})


def test_a_full_login_plane_refuses_a_batch_the_fleet_cap_would_allow():
    """12G/10G fleet with room, 8G plane full on both hosts."""
    readings = [
        _r("daniel-box", 12 * GIB, 2 * GIB, plane_cap=8 * GIB, plane_held=8 * GIB),
        _r("daniel-server", 10 * GIB, 1 * GIB, plane_cap=8 * GIB, plane_held=8 * GIB),
    ]
    with pytest.raises(NoHeadroom):
        place(["a"], readings)


def test_the_refusal_names_which_cap_the_number_came_from():
    """A min() over two caps is unreadable without it: the fleet here looks 9 GiB free."""
    readings = [
        _r("daniel-box", 12 * GIB, 2 * GIB, plane_cap=8 * GIB, plane_held=8 * GIB)
    ]
    with pytest.raises(NoHeadroom) as exc:
        place(["a"], readings)
    assert "under its login-plane cap" in str(exc.value)

    fleet_bound = [
        _r("daniel-box", 12 * GIB, 12 * GIB, plane_cap=8 * GIB, plane_held=1 * GIB)
    ]
    with pytest.raises(NoHeadroom) as exc:
        place(["a"], fleet_bound)
    assert "under its fleet cap" in str(exc.value)


def test_a_full_fleet_refuses_a_batch_the_login_plane_would_allow():
    readings = [
        _r("daniel-box", 12 * GIB, 12 * GIB, plane_cap=8 * GIB, plane_held=1 * GIB),
        _r(
            "daniel-server",
            10 * GIB,
            10 * GIB,
            plane_cap=8 * GIB,
            plane_held=1 * GIB,
        ),
    ]
    with pytest.raises(NoHeadroom):
        place(["a"], readings)


def test_a_batch_is_placed_when_both_the_fleet_and_the_plane_have_room():
    readings = [
        _r("daniel-box", 12 * GIB, 9 * GIB, plane_cap=8 * GIB, plane_held=5 * GIB),
        _r("daniel-server", 10 * GIB, 2 * GIB, plane_cap=8 * GIB, plane_held=1 * GIB),
    ]
    assert place(["a"], readings) == [("a", "daniel-server")]


def test_daniel_box_admits_a_batch_that_leaves_the_floor_above_8_gib():
    """10.5 GiB available, 2 GiB batch: 8.5 GiB remains, so the batch is placed."""
    readings = [_r("daniel-box", 20 * GIB, 1, available=10.5 * GIB)]
    assert place(["a"], readings) == [("a", "daniel-box")]


def test_daniel_box_refuses_a_batch_that_would_take_mem_available_under_8_gib():
    """2026-12-03's shape: the fleet cap has 18 GiB of room, MemAvailable 9.5 GiB.

    With 11.5 GiB the first batch fits and the second does not: each placement spends a
    reservation against the floor.
    """
    roomy_fleet = [_r("daniel-box", 20 * GIB, 2 * GIB, available=9.5 * GIB)]
    with pytest.raises(NoHeadroom) as exc:
        place(["a"], roomy_fleet)
    assert "under its MemAvailable floor" in str(exc.value)
    one_fits = [_r("daniel-box", 20 * GIB, 2 * GIB, available=11.5 * GIB)]
    with pytest.raises(NoHeadroom):
        place(["a", "b"], one_fits)


def test_daniel_box_is_refused_when_mem_available_could_not_be_read():
    """A launch gate that fails open is #11234: no reading means no batch on the control plane."""
    readings = [
        _r("daniel-box", 20 * GIB, 1, available=None),
        _r("daniel-server", 6 * GIB, 1, available=None),
    ]
    assert place(["a"], readings) == [("a", "daniel-server")]
    with pytest.raises(NoHeadroom) as exc:
        place(["a"], readings, pins={"a": "daniel-box"})
    assert "MemAvailable unreadable" in str(exc.value)


def test_the_read_command_is_one_read_only_string():
    for command in (READ_COMMAND, host_read_command(OWN), host_read_command(AGENT)):
        assert "\n" not in command
        for verb in ("rm", "systemctl", ">", "sudo", "kill"):
            assert verb not in command


def test_the_read_command_reads_both_cgroups_an_agent_lives_in():
    """The login plane is where a transient user service actually lands."""
    assert "/sys/fs/cgroup/user.slice/memory.high" in READ_COMMAND
    assert "/sys/fs/cgroup/user.slice/user-$u.slice/memory.high" in READ_COMMAND
    assert "/sys/fs/cgroup/user.slice/user-$u.slice/memory.current" in READ_COMMAND


def test_a_slices_file_cache_is_not_memory_it_holds(tmp_path: Path):
    """9 GiB with 7 GiB of cache is 2 GiB held, 1 GiB of it files on a tmpfs."""
    (tmp_path / "memory.current").write_text(f"{9 * GIB}\n")
    (tmp_path / "memory.high").write_text(f"{13 * GIB}\n")
    (tmp_path / "memory.stat").write_text(
        f"anon {GIB}\nfile {8 * GIB}\nshmem {GIB}\n"
        f"inactive_file {4 * GIB}\nactive_file {3 * GIB}\n"
        f"workingset_activate_file {GIB}\n"
    )
    done = run(["bash", "-c", slice_read(str(tmp_path))])
    assert done.stdout.split() == [str(2 * GIB), str(13 * GIB)]


def test_the_read_command_reads_the_running_users_own_login_plane():
    """The `claude` agent user launches into its own slice, not uid 1000's."""
    assert READ_COMMAND.startswith("u=$(id -u); ")
    assert "pgrep -c -x claude -u $u" in READ_COMMAND
    assert "1000" not in READ_COMMAND


def test_read_host_goes_over_ssh_only_for_the_other_host():
    tools, run = fake_tools(
        {
            "daniel-server": ok(
                f"1\n10737418240\n2\n8589934592\n0\n{AVAILABLE_KB}{HOST_KEY}\n"
            )
        }
    )
    assert read_host(tools, "daniel-server") == HostReading(
        "daniel-server", 10737418240, 1, 8589934592, 2, 0, HOST_KEY,
        mem_available_bytes=15278380 * 1024,
    )  # fmt: skip
    # One call, not two: the signing-key read rides the headroom read's connection.
    assert run.calls == [("daniel-server", host_read_command(OWN), None)]


def test_read_host_reports_an_unreachable_host_as_a_string():
    tools, _ = fake_tools({})
    err = read_host(tools, "daniel-server")
    assert isinstance(err, str) and "refused" in err
