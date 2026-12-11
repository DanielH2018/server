"""The line for the landing turn: who stands in it, and what its holder answers.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_line.py
"""

import os
import subprocess
import sys

import pytest

from deploy_tools.land_lib import line
from lib.proc_testing import fake_bin, path_with

HEAD = "a" * 40
MOVED = "b" * 40


@pytest.fixture
def the_line(tmp_path):
    return line.here(tmp_path / "line")


def _waiting(the_line) -> list[str]:
    return the_line("waiting", str(line.FRESH_S)).splitlines()


def _answer(reply: str) -> str:
    """The answer in a `join` or `stand` reply."""
    return (reply.splitlines()[0].split()[1:] or [""])[0]


def test_a_landing_that_joins_is_in_the_line_until_it_leaves(the_line, tmp_path):
    assert _answer(the_line("join", "7", HEAD, "1")) == ""
    the_line("join", "9", MOVED, "2")
    assert _waiting(the_line) == [f"7 {HEAD} 1", f"9 {MOVED} 2"]
    the_line("leave", "7")
    the_line("leave", "7")  # leaving twice is no error
    assert _waiting(the_line) == [f"9 {MOVED} 2"]
    # Nothing but the places is left behind.
    assert os.listdir(tmp_path / "line") == ["9"]


def test_the_first_join_takes_its_ticket_from_the_clock_and_a_rejoin_keeps_it(
    the_line, tmp_path
):
    ticket = the_line("join", "7", HEAD, "").split()[0]
    assert int(ticket) > 0
    assert (tmp_path / "line" / "7").read_text().split() == [HEAD, f"@{ticket}"]
    the_line("leave", "7")
    assert the_line("join", "7", line.NO_HEAD, ticket).split() == [ticket]


def test_a_stand_reads_every_other_fresh_waiting_place_with_its_ticket(
    the_line, tmp_path
):
    the_line("join", "7", HEAD, "5")
    the_line("join", "9", MOVED, "3")
    the_line("join", "8", line.NO_HEAD, "4")
    the_line("join", "6", HEAD, "2")
    the_line("answer", "6", HEAD, line.MERGED)
    # A place a landing on older code wrote: a head and no ticket.
    (tmp_path / "line" / "10").write_text(f"{HEAD}\n")
    # A place whose landing stopped refreshing it more than `FRESH_S` ago.
    the_line("join", "11", HEAD, "1")
    os.utime(tmp_path / "line" / "11", (0, 0))
    reply = the_line("stand", "7", HEAD, "5").splitlines()
    assert reply[0] == "5"
    assert sorted(reply[1:]) == ["10 0", "8 4", "9 3"]
    # A holder stacks the drafts alone, and reads the older landing's place as the oldest.
    assert _waiting(the_line) == [f"10 {HEAD} 0", f"7 {HEAD} 5", f"9 {MOVED} 3"]


def test_a_stand_reads_the_conflict_a_place_recorded_for_its_own_head_until_it_leaves(
    the_line, tmp_path
):
    tip = "c" * 40
    the_line("join", "9", MOVED, "3")
    the_line("join", "8", HEAD, "4")
    the_line("conflict", "9", MOVED, tip)
    # A record for a head the place no longer names stands for nothing.
    the_line("conflict", "8", MOVED, tip)
    _, others = line.Place(the_line, "7", print).stand(HEAD)
    assert {(p.pr, p.ticket, p.conflicts_on) for p in others} == {
        ("9", 3, tip),
        ("8", 4, ""),
    }
    the_line("leave", "9")
    the_line("join", "9", MOVED, "3")
    assert "9 3" in the_line("stand", "7", HEAD, "5").splitlines()
    assert not (tmp_path / "line" / f"9.{os.getuid()}.conflict").exists()


def test_an_answer_keeps_a_places_ticket_and_an_older_landings_format(
    the_line, tmp_path
):
    the_line("join", "7", HEAD, "5")
    the_line("answer", "7", HEAD, line.SPLIT)
    assert (tmp_path / "line" / "7").read_text().split() == [HEAD, "@5", line.SPLIT]
    (tmp_path / "line" / "8").write_text(f"{HEAD}\n")
    the_line("answer", "8", HEAD, line.MERGED)
    assert (tmp_path / "line" / "8").read_text().split() == [HEAD, line.MERGED]


def test_a_bulk_place_keeps_its_mark_through_a_stand_and_an_answer(the_line, tmp_path):
    tip = "c" * 40
    the_line("join", "9", MOVED, "3", line.BULK)
    the_line("conflict", "9", MOVED, tip)
    the_line("join", "8", HEAD, "4")
    # A landing on older code reads the first `@` word as the ticket, and no answer.
    assert (tmp_path / "line" / "9").read_text().split() == [MOVED, "@3", line.BULK]
    _, others = line.Place(the_line, "7", print).stand(HEAD)
    assert {(p.pr, p.ticket, p.bulk, p.conflicts_on) for p in others} == {
        ("9", 3, True, tip),
        ("8", 4, False, ""),
    }
    assert [(p.pr, p.bulk) for p in line.waiting(the_line, "7")] == [
        ("8", False),
        ("9", True),
    ]
    the_line("answer", "9", MOVED, line.SPLIT)
    assert (tmp_path / "line" / "9").read_text().split() == [
        MOVED,
        "@3",
        line.BULK,
        line.SPLIT,
    ]


def test_a_place_takes_its_lane_once_and_stands_in_it_on_every_ask(the_line):
    asked = []

    def bulk() -> bool:
        asked.append(True)
        return True

    place = line.Place(the_line, "7", print, bulk)
    place.stand(HEAD)
    place.leave()
    place.stand(HEAD)
    assert asked == [True]
    assert place.at(HEAD).bulk
    assert [p.bulk for p in line.waiting(the_line, "8")] == [True]


def test_an_answer_reaches_the_landing_that_stands_with_that_head(the_line):
    the_line("join", "7", HEAD, "1")
    the_line("answer", "7", HEAD, line.MERGED)
    assert _answer(the_line("stand", "7", HEAD, "1")) == line.MERGED
    assert _waiting(the_line) == []
    assert _answer(the_line("stand", "7", MOVED, "1")) == ""
    assert _waiting(the_line) == [f"7 {MOVED} 1"]


def test_the_seconds_beside_merged_reach_the_landing_and_keep_its_place_out_of_the_line(
    the_line,
):
    the_line("join", "7", HEAD, "1")
    the_line("join", "9", MOVED, "2")
    the_line("answer", "7", HEAD, *line.Answer(line.MERGED, 840).words())
    first = the_line("stand", "7", HEAD, "1").splitlines()[0].split()
    assert line.Answer.read(first[1:]) == line.Answer(line.MERGED, 840)
    assert the_line("stand", "9", MOVED, "2").splitlines()[1:] == []
    assert _waiting(the_line) == [f"9 {MOVED} 2"]


@pytest.mark.parametrize(
    ("words", "read"),
    [
        pytest.param([], line.Answer(), id="no-answer"),
        pytest.param([line.MERGED], line.Answer(line.MERGED), id="older-holder"),
        pytest.param([line.MERGED, "x"], line.Answer(line.MERGED), id="not-seconds"),
        pytest.param([line.ALONE], line.Answer(line.ALONE), id="alone"),
    ],
)
def test_an_answer_with_no_seconds_beside_it_reads_none(words, read):
    assert line.Answer.read(words) == read


def test_a_second_answer_leaves_the_first_in_place(the_line):
    the_line("join", "7", HEAD, "1")
    the_line("answer", "7", HEAD, line.MERGED)
    the_line("answer", "7", HEAD, line.ALONE)
    assert _answer(the_line("stand", "7", HEAD, "1")) == line.MERGED


@pytest.mark.parametrize(
    ("then", "waiting"),
    [(line.ALONE, []), ("", [f"7 {HEAD} 1"])],
    ids=["alone", "no-answer"],
)
def test_a_split_place_takes_the_holders_final_answer(the_line, then, waiting):
    the_line("join", "7", HEAD, "1")
    the_line("answer", "7", HEAD, line.SPLIT)
    # A split place is not waiting, so no other holder stacks it.
    assert _waiting(the_line) == []
    the_line("answer", "7", HEAD, then)
    assert _answer(the_line("stand", "7", HEAD, "1")) == then
    assert _waiting(the_line) == waiting


def test_a_landing_that_joins_never_reads_an_answer_left_for_an_earlier_one(the_line):
    the_line("join", "7", HEAD, "1")
    the_line("answer", "7", HEAD, line.MERGED)
    assert _answer(the_line("join", "7", HEAD, "1")) == ""
    assert _answer(the_line("stand", "7", HEAD, "1")) == ""


@pytest.mark.parametrize("pr", ["7", "8"], ids=["another-head", "nobody-standing"])
def test_an_answer_for_a_head_nobody_stands_with_is_dropped(the_line, tmp_path, pr):
    the_line("join", "7", MOVED, "1")
    the_line("answer", pr, HEAD, line.MERGED)
    # The line is untouched: one place, still waiting with its own head and unanswered.
    assert os.listdir(tmp_path / "line") == ["7"]
    assert not (tmp_path / "line" / "8").is_symlink()


@pytest.mark.parametrize("pr", ["../turn.lock", "7/8", "", "."])
def test_a_place_is_named_by_a_number_and_nothing_else(the_line, tmp_path, pr):
    (tmp_path / "turn.lock").touch()
    with pytest.raises(ValueError, match="not a pull request number"):
        the_line("leave", pr)
    assert (tmp_path / "turn.lock").exists()


def test_the_line_is_a_sticky_directory_every_user_can_write_whatever_the_umask(
    the_line, tmp_path
):
    old = os.umask(0o077)
    try:
        the_line("join", "7", HEAD, "1")
    finally:
        os.umask(old)
    assert (tmp_path / "line").stat().st_mode & 0o7777 == 0o1777


def test_every_user_can_read_a_place_and_a_record_whatever_the_writers_umask(
    the_line, tmp_path
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    old = os.umask(0o077)
    try:
        the_line("join", "7", HEAD, "1")
        the_line("answer", "7", HEAD, line.SPLIT)
        the_line("record", "7", '{"state": "queued"}')
    finally:
        os.umask(old)
    assert (tmp_path / "line" / "7").stat().st_mode & 0o777 == 0o644
    record = tmp_path / "line" / f"7.{os.getuid()}.state"
    assert record.stat().st_mode & 0o777 == 0o644


# A superscript two passes `str.isdigit`, and `int()` refuses it.
@pytest.mark.parametrize("ticket", ["abc", "\u00b2"], ids=["letters", "a-superscript"])
def test_a_place_whose_ticket_is_not_a_number_is_left_out(the_line, tmp_path, ticket):
    the_line("join", "7", HEAD, "5")
    (tmp_path / "line" / "8").write_text(f"{HEAD} @{ticket}\n", encoding="utf-8")
    assert the_line("stand", "7", HEAD, "5").splitlines() == ["5"]
    assert _waiting(the_line) == [f"7 {HEAD} 5"]


def test_an_operation_the_line_does_not_have_is_refused(the_line):
    with pytest.raises(ValueError, match="no such operation on the line: jump"):
        the_line("jump")


def test_a_landing_on_another_host_stands_in_the_same_line_over_ssh(
    the_line, tmp_path, ssh_here
):
    remote = line.over_ssh("turn-host", tmp_path / "line")
    the_line("join", "9", MOVED, "1")
    assert remote("join", "7", HEAD, "2").splitlines() == ["2", "9 1"]
    assert _waiting(the_line) == _waiting(remote) == [f"7 {HEAD} 2", f"9 {MOVED} 1"]
    the_line("answer", "7", HEAD, line.MERGED)
    assert _answer(remote("stand", "7", HEAD, "2")) == line.MERGED
    remote("leave", "7")
    assert not (tmp_path / "line" / "7").exists()


def test_a_state_record_replaces_this_users_last_one_and_takes_no_place(
    the_line, tmp_path, ssh_here
):
    the_line("join", "7", HEAD, "1")
    # The name another user's landing of the same PR writes, which the sticky bit would keep
    # this user from replacing.
    theirs = tmp_path / "line" / f"7.{os.getuid() + 1}.state"
    theirs.write_text('{"state": "verdict"}')
    line.over_ssh("turn-host", tmp_path / "line")("record", "7", '{"state": "queued"}')
    the_line("record", "7", '{"state": "holding"}')
    mine = tmp_path / "line" / f"7.{os.getuid()}.state"
    assert mine.read_text() == '{"state": "holding"}'
    assert theirs.read_text() == '{"state": "verdict"}'
    assert _waiting(the_line) == [f"7 {HEAD} 1"]
    assert sorted(os.listdir(tmp_path / "line")) == sorted(
        ["7", mine.name, theirs.name]
    )


def test_a_record_removes_this_users_records_left_over_a_day_ago_and_nothing_else(
    the_line, tmp_path
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    lines, uid = tmp_path / "line", os.getuid()
    the_line("join", "7", HEAD, "1")
    the_line("publish", "7", HEAD, "7")
    the_line("record", "5", "{}")
    the_line("record", "6", "{}")
    # The name another user's record has; the sticky bit keeps this user from removing it.
    theirs = lines / f"4.{uid + 1}.state"
    theirs.write_text("{}")
    left = (lines / f"6.{uid}.state").stat().st_mtime - line.RECORD_KEPT_S - 60
    for name in (f"5.{uid}.state", "7", f"tip.{uid}", theirs.name):
        os.utime(lines / name, (left, left))
    the_line("record", "8", "{}")
    assert sorted(os.listdir(lines)) == sorted(
        ["7", f"tip.{uid}", theirs.name, f"6.{uid}.state", f"8.{uid}.state"]
    )


def test_the_tip_is_the_newest_holders_record_of_any_user_and_takes_no_place(
    the_line, tmp_path, ssh_here
):
    the_line("join", "7", HEAD, "1")
    assert the_line("tip") == ""
    # Another user's landing held the turn before this one, and left its record behind.
    theirs = tmp_path / "line" / f"tip.{os.getuid() + 1}"
    theirs.write_text(f"5 {MOVED} 5 6\n")
    os.utime(theirs, (1, 1))
    over_ssh = line.over_ssh("turn-host", tmp_path / "line")
    assert over_ssh("tip") == f"5 {MOVED} 5 6"
    over_ssh("publish", "7", HEAD, "7", "9")
    assert the_line("tip") == f"7 {HEAD} 7 9"
    the_line("publish", "7", line.NO_HEAD)
    assert the_line("tip") == f"7 {line.NO_HEAD}"
    assert _waiting(the_line) == [f"7 {HEAD} 1"]


def test_a_link_or_a_fifo_at_a_places_name_is_read_as_no_place_without_blocking(
    the_line, tmp_path
):
    lines = tmp_path / "line"
    the_line("join", "7", HEAD, "5")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(f"{MOVED} @3\n")
    (lines / "9").symlink_to(elsewhere)
    os.mkfifo(lines / "8")
    os.mkfifo(lines / f"tip.{os.getuid() + 1}")

    def turn_host(*args: str) -> str:
        done = subprocess.run(
            [sys.executable, "-c", line._REMOTE, str(lines), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        return done.stdout.strip()

    assert turn_host("stand", "7", HEAD, "5") == "5"
    assert turn_host("tip") == ""


def test_a_turn_host_that_does_not_answer_the_line_raises_oserror(
    tmp_path, monkeypatch
):
    stubs = fake_bin(
        tmp_path / "bin",
        ssh="#!/usr/bin/env bash\necho 'Warning: added a key' >&2\necho 'ssh: no route' >&2\nexit 255\n",
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    with pytest.raises(OSError, match="ssh turn-host: ssh: no route"):
        line.over_ssh("turn-host", tmp_path / "line")("join", "7", HEAD, "1")
