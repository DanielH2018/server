"""`land.sh --status`, over state records written by land_lib's own record writer.

Each held lock is a real `flock`, which the read finds in `/proc/locks`.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_status.py
"""

import contextlib
import fcntl
import io
import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass

import pytest
from deploy_tools import land
from deploy_tools.land_lib import (
    line,
    next_grant,
    serial_lock,
    slots,
    land_status,
    turn,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import (
    HINTS,
    NEXT_LABELS,
    Cause,
    Ending,
    Next,
    Verdict,
)
from deploy_tools.land_lib.transitions import CHECKS, Transitions

NOW = 1_764_300_000.0


@dataclass
class _Tools:
    """The `Boundaries` of a landing on `host`, whose clock reads `t`."""

    host: str
    line: Callable[..., str] | None
    t: float = 0.0

    def now(self) -> float:
        return self.t

    def logger(self, _text: str, /) -> None:
        pass

    def hostname(self) -> str:
        return self.host


def _landing(directory, pr, host, entered):
    """A landing on `host` that entered each `(state, at)` in turn, through `Transitions`."""
    tools = _Tools(host, line.here(directory))
    writer = Transitions(pr, tools)
    for state, at in entered:
        tools.t = at
        writer.enter(state)
    return writer


@pytest.fixture
def lock_dir(tmp_path):
    return tmp_path


@pytest.fixture
def records(lock_dir):
    return lock_dir / line.DIR.name


@pytest.fixture
def hold(lock_dir):
    """Take an exclusive flock on each named file in `lock_dir`, as a landing does."""
    with contextlib.ExitStack() as stack:

        def take(*names: str) -> None:
            for name in names:
                handle = stack.enter_context(open(lock_dir / name, "w"))
                fcntl.flock(handle, fcntl.LOCK_EX)

        yield take


def _printed(lock_dir, hostname="daniel-box") -> dict:
    """The status as `--status` prints it, which is what the deploy UI reads."""
    return json.loads(json.dumps(asdict(land_status.read(lock_dir, hostname, NOW))))


def _rows(lock_dir, hostname="daniel-box"):
    return _printed(lock_dir, hostname)["landings"]


def _gone_pid() -> int:
    child = subprocess.Popen(["true"])
    child.wait()
    return child.pid


def test_landings_of_both_hosts_carry_state_progress_and_queue_is_clean(
    lock_dir, records, hold
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    holder = _landing(
        records,
        "101",
        "daniel-box",
        [
            (State.QUEUED, NOW - 300),
            (State.HOLDING, NOW - 200),
            (State.TESTING, NOW - 90),
        ],
    )
    holder.progress(4, 11, CHECKS)
    _landing(records, "202", "daniel-server", [(State.QUEUED, NOW - 60)])
    _landing(records, "303", "daniel-box", [(State.MERGED, NOW - 30)])
    hold(serial_lock.lock_name("202"))
    got = [
        {k: row[k] for k in ("pr", "host", "state", "progress", "queue", "position")}
        | {"merged": row["merged"], "passed": [h["state"] for h in row["history"]]}
        for row in _rows(lock_dir)
    ]
    assert got == [
        {
            "pr": "101",
            "host": "daniel-box",
            "state": "testing",
            "progress": {"done": 4, "total": 11, "what": CHECKS},
            "queue": "turn",
            "position": None,
            "merged": False,
            "passed": ["queued", "holding"],
        },
        {
            "pr": "202",
            "host": "daniel-server",
            "state": "queued",
            "progress": None,
            "queue": "waiting",
            "position": 1,
            "merged": False,
            "passed": [],
        },
        {
            "pr": "303",
            "host": "daniel-box",
            "state": "merged",
            "progress": None,
            "queue": "",
            "position": None,
            "merged": True,
            "passed": [],
        },
    ]


def test_a_stepped_out_landings_row_names_what_it_gave_the_turn_back_for_is_clean(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    reason = "to wait in line for PR #77's serial landing to end"
    _landing(records, "40", "daniel-box", [(State.HOLDING, NOW - 90)]).enter(
        State.YIELDED, reason
    )
    _landing(records, "10", "daniel-box", [(State.QUEUED, NOW - 50)])
    path = records / f"10.{os.getuid()}.state"
    older = {k: v for k, v in json.loads(path.read_text()).items() if k != "reason"}
    path.write_text(json.dumps(older))
    assert [(r["pr"], r["queue"], r["reason"]) for r in _rows(lock_dir)] == [
        ("10", "waiting", ""),
        ("40", "stepped-out", reason),
    ]


def test_waiting_landings_rank_by_when_they_queued_then_the_stepped_out_is_clean(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "30", "daniel-box", [(State.QUEUED, NOW - 10)])
    _landing(records, "10", "daniel-box", [(State.QUEUED, NOW - 50)])
    _landing(
        records,
        "40",
        "daniel-box",
        [(State.HOLDING, NOW - 90), (State.YIELDED, NOW - 80)],
    )
    _landing(records, "20", "daniel-box", [(State.QUEUED, NOW - 30)])
    assert [(r["pr"], r["queue"], r["position"]) for r in _rows(lock_dir)] == [
        ("10", "waiting", 1),
        ("20", "waiting", 2),
        ("30", "waiting", 3),
        ("40", "stepped-out", None),
    ]


def test_waiting_landings_rank_by_their_ticket_in_the_line_is_clean(lock_dir, records):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "10", "daniel-box", [(State.QUEUED, NOW - 50)])
    _landing(records, "20", "daniel-box", [(State.QUEUED, NOW - 30)])
    _landing(
        records, "30", "daniel-box", [(State.QUEUED, NOW - 10), (State.AHEAD, NOW - 5)]
    )
    # 10 stepped out and came back, so it entered `queued` first but holds the newest ticket.
    the_line = line.here(records)
    for pr, asked in (("10", NOW - 20), ("20", NOW - 40), ("30", NOW - 60)):
        the_line("join", pr, line.NO_HEAD, str(int(asked * 1e9)))
    assert [(r["pr"], r["state"], r["position"]) for r in _rows(lock_dir)] == [
        ("30", "ahead", 1),
        ("20", "queued", 2),
        ("10", "queued", 3),
    ]


def test_a_landing_whose_process_is_gone_here_leaves_the_queue_is_flagged(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "50", "daniel-box", [(State.QUEUED, NOW - 100)])
    [live] = _rows(lock_dir)
    assert (live["alive"], live["queue"], live["position"]) == (True, "waiting", 1)
    path = records / f"50.{os.getuid()}.state"
    path.write_text(json.dumps({**json.loads(path.read_text()), "pid": _gone_pid()}))
    [dead] = _rows(lock_dir)
    assert (dead["alive"], dead["queue"], dead["position"]) == (False, "", None)


def test_a_landing_on_another_host_without_its_pr_lock_is_unknown_not_dead_is_flagged(
    lock_dir, records, hold
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "55", "daniel-server", [(State.HOLDING, NOW - 100)])
    _landing(records, "56", "daniel-box", [(State.QUEUED, NOW - 50)])
    assert [
        (r["pr"], r["alive"], r["queue"], r["position"]) for r in _rows(lock_dir)
    ] == [
        ("56", True, "waiting", 1),
        ("55", None, "", None),
    ]
    hold(serial_lock.lock_name("55"))
    assert [(r["pr"], r["alive"], r["queue"]) for r in _rows(lock_dir)] == [
        ("55", True, "turn"),
        ("56", True, "waiting"),
    ]


def test_the_newest_record_of_a_pr_wins_and_a_verdict_leaves_the_queue_is_flagged(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    writer = _landing(records, "70", "daniel-server", [(State.QUEUED, NOW - 100)])
    mine = records / f"70.{os.getuid()}.state"
    older = json.loads(mine.read_text())
    (records / f"70.{os.getuid() + 1}.state").write_text(
        json.dumps({**older, "since": NOW - 500})
    )
    (records / "80.1000.state").write_text("{not json")
    _landing(
        records, "90", "daniel-server", [(State.QUEUED, NOW - 3 * line.RECORD_KEPT_S)]
    )
    assert [(r["pr"], r["since"]) for r in _rows(lock_dir)] == [("70", NOW - 100)]
    writer.end("settled")
    found = _printed(lock_dir)
    assert found["landings"] == []
    assert [(e["pr"], e["verdict"]) for e in found["ended"]] == [("70", "settled")]


def test_an_unreadable_record_is_named_and_the_others_still_show_is_flagged(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "11", "daniel-server", [(State.QUEUED, NOW - 30)])
    hidden = records / "12.4242.state"
    hidden.write_text("{}")
    hidden.chmod(0)
    found = _printed(lock_dir)
    assert [r["pr"] for r in found["landings"]] == ["11"]
    assert found["unavailable"] == (
        f"1 state record(s) in {line.DIR.name} cannot be read"
    )


def test_a_link_a_fifo_or_undecodable_bytes_at_a_records_name_is_skipped_is_flagged(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    _landing(records, "11", "daniel-box", [(State.QUEUED, NOW - 30)])
    elsewhere = lock_dir / "elsewhere.json"
    record = json.loads((records / f"11.{os.getuid()}.state").read_text())
    elsewhere.write_text(json.dumps({**record, "pr": "12"}))
    (records / "12.1000.state").symlink_to(elsewhere)
    os.mkfifo(records / "13.1000.state")
    (records / "14.1000.state").write_bytes(b"\xff\xfe")
    (records / "15.1000.state").write_bytes(b" " * (land_status.MAX_RECORD_BYTES + 1))
    found = _printed(lock_dir)
    assert [r["pr"] for r in found["landings"]] == ["11"]
    assert found["unavailable"] == ""


def test_every_landing_state_has_a_label_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    assert set(land_status.LABELS) == set(State)


def test_every_landing_state_is_in_exactly_one_stage_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    staged = [s for _, members in land_status.STAGES for s in members]
    assert sorted(staged) == sorted(State)


def test_a_state_this_code_does_not_know_reads_by_its_raw_name_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    assert land_status.label("a-newer-state") == "a-newer-state"


def test_every_verdict_has_a_hint_and_every_next_action_a_label_is_clean(lock_dir):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing logs
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    assert set(HINTS) == set(Verdict)
    assert {tone for tone, _ in HINTS.values()} <= {"ok", "none", "warn", "bad"}
    assert set(NEXT_LABELS) == set(Next)
    found = _printed(lock_dir)
    assert found["verdicts"]["deferred"]["tone"] == "warn"
    assert found["next"]["done"]["label"] == NEXT_LABELS[Next.DONE]
    assert found["next"]["done"]["finished"] and not found["next"]["rerun"]["finished"]
    promoted = {n for n, action in found["next"].items() if action["promotion"]}
    assert promoted == {"wait:landing-clear"}
    assert found["regraded_by"] == {"unhealthy": "settled"}


def test_turn_locks_name_the_serial_holder_and_count_the_slots_is_clean(lock_dir, hold):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    hold(serial_lock.SERIAL_NAME, serial_lock.lock_name("321"), *slots.SLOT_NAMES[:2])
    (lock_dir / serial_lock.HOLDER_NAME).write_text("321\n")
    assert asdict(land_status.turn_locks(lock_dir, [], NOW)) == {
        "turn_held": False,
        "serial": {"held": True, "pr": "321"},
        "slots": {"used": 2, "of": len(slots.SLOT_NAMES)},
        "next": {"held": False, "pr": ""},
        "batch": None,
        "jobs": None,
    }


def _jobs_written(records, count: str, at: float) -> dict:
    """The `turn.jobs` read after a landing wrote `count` beside the line at epoch `at`."""
    line.here(records)("jobs", count)
    os.utime(records / f"jobs.{os.getuid()}", (at, at))
    return _printed(records.parent)["turn"]["jobs"]


def test_the_ci_jobs_in_flight_are_the_newest_count_against_the_cap_is_clean(records):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    assert _jobs_written(records, "13", NOW - 30) == {
        "running": 13,
        "of": queue_machine.JOB_CAP,
        "read_at": NOW - 30,
        "stale": False,
    }


def test_a_ci_jobs_count_older_than_the_lines_freshness_reads_stale_is_flagged(
    records,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    got = _jobs_written(records, "13", NOW - line.FRESH_S - 1)
    assert (got["running"], got["stale"]) == (13, True)


def test_a_serial_holder_whose_landing_is_gone_names_no_pr_is_flagged(lock_dir, hold):
    hold(turn.LOCK.name, serial_lock.SERIAL_NAME)
    (lock_dir / serial_lock.HOLDER_NAME).write_text("321\n")
    got = asdict(land_status.turn_locks(lock_dir, [], NOW))
    assert (got["turn_held"], got["serial"]) == (True, {"held": True, "pr": ""})


def _pipeline(lock_dir, records, hold, held_names, tip=("101", "a" * 40, "101", "7")):
    """The holder 101 in the turn, 202 waiting in `ahead`, and the holder's record `tip`."""
    _landing(records, "101", "daniel-box", [(State.HOLDING, NOW - 60)])
    _landing(records, "202", "daniel-box", [(State.AHEAD, NOW - 30)])
    _landing(records, "303", "daniel-box", [(State.QUEUED, NOW - 20)])
    line.here(records)("publish", *tip)
    hold(turn.LOCK.name, *held_names)
    return _printed(lock_dir)["turn"]


def test_the_next_lock_names_the_landing_whose_run_started_ahead_is_clean(
    lock_dir, records, hold
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    got = _pipeline(lock_dir, records, hold, [next_grant.LOCK_NAME])
    assert got["next"] == {"held": True, "pr": "202"}
    assert got["batch"] == {"pr": "101", "prs": ["101", "7"]}


def test_a_free_next_lock_names_no_holder_and_a_stale_tip_no_batch_is_flagged(
    lock_dir, records, hold
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    got = _pipeline(lock_dir, records, hold, [], tip=("99", "b" * 40, "99"))
    assert (got["next"], got["batch"]) == ({"held": False, "pr": ""}, None)
    line.here(records)("publish", "101", line.NO_HEAD)
    assert _printed(lock_dir)["turn"]["batch"] is None


def test_ended_landings_come_newest_first_with_their_verdicts_is_clean(
    lock_dir, records
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    for pr, verdict, ended in (
        ("1", "settled", NOW - 60),
        ("2", "unhealthy", NOW - 30),
        ("3", "settled", NOW - line.RECORD_KEPT_S - 1),
    ):
        _landing(records, pr, "daniel-box", [(State.QUEUED, ended - 10)])
        writer = Transitions(pr, _Tools("daniel-box", line.here(records), ended))
        writer.end(verdict)
    found = _printed(lock_dir)
    assert [
        (e["pr"], e["state"], e["verdict"], e["since"]) for e in found["ended"]
    ] == [
        ("2", "verdict", "unhealthy", NOW - 30),
        ("1", "verdict", "settled", NOW - 60),
    ]


def test_an_ended_row_carries_its_cause_tags_and_next_action_is_clean(
    lock_dir, records
):
    writer = _landing(records, "4", "daniel-server", [(State.PROMOTING, NOW - 20)])
    writer.end(
        Verdict.DEFERRED,
        Ending(Cause.PROMOTE_TIMEOUT, ("sonarr", "radarr"), Next.FIX_AND_RERUN),
    )
    (row,) = _printed(lock_dir)["ended"]
    assert (row["cause"], row["tags"], row["next"]) == (
        "promote-timeout",
        ["sonarr", "radarr"],
        "fix-and-rerun",
    )


def test_held_promotion_and_soak_causes_are_listed_and_a_ci_red_landings_is_not_is_flagged(
    lock_dir, records
):
    held = _landing(records, "6", "daniel-box", [(State.PROMOTING, NOW - 30)])
    held.end(
        Verdict.DEPLOY_FAILED,
        Ending(Cause.PROMOTE_HELD, ("sonarr",), Next.WAIT_LANDING_CLEAR),
    )
    red = _landing(records, "7", "daniel-box", [(State.MASTER_CI, NOW - 20)])
    red.end(Verdict.CI_RED, Ending(Cause.OWN_RED, ("radarr",), Next.FIX_AND_RERUN))
    _landing(records, "8", "daniel-box", [(State.TESTING, NOW - 9)]).end("refused")
    found = _printed(lock_dir)
    assert found["soak_causes"] == ["soak-failed"]
    causes = found["promotion_causes"]
    assert causes == ["promote-held", "promote-timeout"]
    listed = {r["pr"]: (r["cause"] in causes, r["merged_at"]) for r in found["ended"]}
    assert listed == {"6": (True, NOW - 30), "7": (False, NOW - 20), "8": (False, None)}


def test_a_record_written_without_cause_tags_or_next_reads_as_none_is_flagged(
    lock_dir, records
):
    writer = _landing(records, "5", "daniel-server", [(State.GRADING, NOW - 20)])
    writer.end(Verdict.SETTLED)
    mine = records / f"5.{os.getuid()}.state"
    older = json.loads(mine.read_text())
    for key in ("cause", "tags", "next"):
        del older[key]
    mine.write_text(json.dumps(older))
    (row,) = _printed(lock_dir)["ended"]
    assert (row["verdict"], row["cause"], row["tags"], row["next"]) == (
        "settled",
        "",
        [],
        "",
    )


def _main(argv, hostname):
    out, err = io.StringIO(), io.StringIO()
    tools = land.Tools()
    tools.hostname = lambda: hostname
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = land.main(argv, tools)
    return rc, out.getvalue(), err.getvalue()


def test_status_prints_one_json_line_on_the_turn_host_is_clean(
    monkeypatch, lock_dir, hold
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    monkeypatch.setenv(serial_lock.TURN_DIR_ENV, str(lock_dir))
    hold(turn.LOCK.name)
    rc, out, _ = _main(["--status"], "daniel-box")
    assert rc == 0 and out.count("\n") == 1
    found = json.loads(out)
    assert (found["landings"], found["turn"]["turn_held"]) == ([], True)


def test_status_off_the_turn_host_refuses_rather_than_read_an_empty_line_is_flagged(
    monkeypatch,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    monkeypatch.delenv(serial_lock.TURN_DIR_ENV)
    rc, out, err = _main(["--status"], "daniel-server")
    assert (rc, out) == (1, "")
    assert "reads the landing line on daniel-box" in err
