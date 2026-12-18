"""A landing's transition lines and state records, read through the fakes of a whole landing.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_transitions.py
"""

import json
import os
from dataclasses import replace
from itertools import pairwise

import pytest
from _land_fakes import EPOCH, PRIMARY, Fakes, build_classifier, build_tools
from _land_turn_fakes import HEAD, MERGED, OPEN, START_VIEW
from deploy_tools import land
from deploy_tools.land_lib import next_grant
from deploy_tools.land_lib.options import Options
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.transitions import EVENT, HOLD_READ, SERIAL_RELEASED
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict

from lib import host_modules
from host_lib import parse_logfmt

LAND = ["--arm-merge", "--await-merge"]


def _fakes(polls, **kwargs) -> Fakes:
    """A draft PR that `--arm-merge --await-merge` lands, polled as `polls` read."""
    return Fakes(
        gh_views={
            "state,title,body,reviewDecision": {
                "state": "OPEN",
                "title": "Record each state",
                "body": "",
            },
            "headRefOid": {"headRefOid": HEAD},
            "state,mergeable,headRefOid": list(polls),
            START_VIEW: {"isDraft": True, **OPEN},
        },
        **kwargs,
    )


def _settles() -> Fakes:
    """A draft whose run is pending for one poll, then green, and whose promotion settles."""
    return _fakes(
        [OPEN, OPEN, MERGED],
        await_ci=[(75, "pending"), (0, "CI green")],
        land_wait=[
            WaitResult(WaitVerdict.SETTLED, detail="1 applied", tags=("sonarr",))
        ],
    )


def _moves(calls) -> list[dict[str, str]]:
    """The transition lines among the `logger` calls, parsed."""
    lines = [parse_logfmt(c[1][0]) for c in calls if c[0] == "logger"]
    return [fields for fields in lines if fields.get("event") == EVENT]


def _records(calls) -> list[dict]:
    """Every state record the landing wrote, oldest first."""
    return [json.loads(c[1][1]) for c in calls if c[0] == "record"]


def _assert_each_move_follows_the_last(moves, verdict: str) -> None:
    assert moves, "the landing wrote no transition line"
    for before, after in pairwise([{"to": ""}, *moves]):
        assert after["from"] == before["to"], moves
        assert after["pr"] == "999" and float(after["at"]) > EPOCH, after
    assert [m["verdict"] for m in moves] == [""] * (len(moves) - 1) + [verdict]
    assert moves[-1]["to"] == State.VERDICT


def test_a_settled_landing_writes_a_transition_line_for_each_state_it_entered(land_run):
    rc, out, _, calls, _ = land_run(LAND, _settles())
    assert rc == 0 and "VERDICT: settled" in out, out
    moves = _moves(calls)
    _assert_each_move_follows_the_last(moves, "settled")
    assert [m["to"] for m in moves] == [
        "armed",
        "queued",
        "holding",
        "testing",
        "merging",
        "merged",
        "resolving",
        "master-ci",
        "promoting",
        "host-wait",
        "grading",
        "verdict",
    ]


def test_a_settled_landing_leaves_a_state_record_naming_its_verdict_and_history(
    land_run,
):
    _, _, _, calls, _ = land_run(LAND, _settles())
    moves, last = _moves(calls), _records(calls)[-1]
    assert (last["pr"], last["host"], last["pid"]) == ("999", "daniel-box", os.getpid())
    assert (last["state"], last["verdict"]) == ("verdict", "settled")
    assert last["since"] == float(moves[-1]["at"])
    assert last["history"] == [
        {"state": m["to"], "since": float(m["at"])} for m in moves[:-1]
    ]


def _ends(wait: WaitResult, **kwargs) -> Fakes:
    """A draft that merges at once and whose promotion wait ends as `wait`."""
    return _fakes(
        [OPEN, MERGED], await_ci=[(0, "CI green")], land_wait=[wait], **kwargs
    )


@pytest.mark.parametrize(
    ("fakes", "verdict", "cause", "next_action"),
    [
        (_settles(), "settled", "", "done"),
        (
            _ends(
                WaitResult(
                    WaitVerdict.GAVE_UP,
                    "promote-timeout",
                    "no promotion covered it",
                    tags=("sonarr",),
                )
            ),
            "deferred",
            "promote-timeout",
            "fix-and-rerun",
        ),
        (
            _ends(
                WaitResult(WaitVerdict.SETTLED, detail="1 applied", tags=("sonarr",)),
                gate=(False, ["sonarr: unhealthy"]),
            ),
            "unhealthy",
            "",
            "fix-and-rerun",
        ),
    ],
)
def test_the_verdicts_state_record_names_its_cause_tags_and_the_result_lines_next(
    land_run, fakes, verdict, cause, next_action
):
    _, out, _, calls, _ = land_run(LAND, fakes)
    (result,) = _results(out)
    printed = parse_logfmt(result.removeprefix("LAND-RESULT: "))
    last = _records(calls)[-1]
    assert (last["verdict"], last["cause"], last["next"]) == (
        verdict,
        cause,
        next_action,
    )
    assert (printed["cause"], printed["next"]) == (cause or "-", next_action)
    assert last["tags"] == ["sonarr"]


def test_a_state_before_the_verdict_names_no_cause_tags_or_next(land_run):
    _, _, _, calls, _ = land_run(LAND, _settles())
    assert {
        (r["cause"], tuple(r["tags"]), r["next"])
        for r in _records(calls)
        if r["state"] != "verdict"
    } == {("", (), "")}


def test_the_master_ci_wait_counts_its_checks_in_the_state_record(land_run):
    fakes = _settles()
    fakes.checks = (4, 9)
    _, _, _, calls, _ = land_run(LAND, fakes)
    assert {
        "state": "master-ci",
        "progress": {"done": 4, "total": 9, "what": "checks finished"},
    } in [{"state": r["state"], "progress": r["progress"]} for r in _records(calls)]


def test_only_the_line_into_queued_names_the_kind_of_the_prs_files(land_run):
    fakes = _settles()
    fakes.gh_views["files,headRefOid"] = [
        {"files": [{"path": "docs/landing.md"}], "headRefOid": HEAD}
    ]
    _, _, _, calls, _ = land_run(LAND, fakes)
    kinds = {m["to"]: m.get("kind") for m in _moves(calls)}
    assert kinds.pop("queued") == "quiet"
    assert set(kinds.values()) == {None}


def test_a_serial_landing_gives_the_serial_lock_up_after_its_verdict_and_logs_when(
    land_run,
):
    fakes = _settles()
    fakes.gh_views["files,headRefOid"] = [
        {
            "files": [{"path": "k8s/roles/longhorn/defaults/main.yml"}],
            "headRefOid": HEAD,
        }
    ]
    rc, out, _, calls, _ = land_run(LAND, fakes)
    assert rc == 0, out

    def logged(text: str) -> list[int]:
        return [i for i, c in enumerate(calls) if c[0] == "logger" and text in c[1][0]]

    (verdict,) = logged("to=verdict")
    (freed,) = [i for i, c in enumerate(calls) if c[0] == "release_serial"]
    (released,) = logged(f"event={SERIAL_RELEASED} ")
    assert verdict < freed < released
    line = parse_logfmt(calls[released][1][0])
    assert line["pr"] == "999"
    assert float(line["at"]) >= float(_moves(calls)[-1]["at"])


def test_a_landing_that_reads_a_hold_logs_it_for_the_replay(land_run):
    fakes = replace(_settles(), deploy_hold="abc123")
    fakes.gh_views["files,headRefOid"] = [
        {"files": [{"path": "k8s/roles/sonarr/defaults/main.yml"}], "headRefOid": HEAD}
    ]
    rc, out, _, calls, _ = land_run(LAND, fakes)
    assert rc == 75, out
    read = [
        parse_logfmt(c[1][0])
        for c in calls
        if c[0] == "logger" and c[1][0].startswith(f"event={HOLD_READ} ")
    ]
    assert read and all(r["pr"] == "999" for r in read)
    assert "holds 'abc123'" in read[0]["hold"]


@pytest.mark.parametrize("is_draft", [True, False])
def test_the_line_into_queued_says_whether_the_landing_stands_with_a_draft(
    land_run, is_draft
):
    fakes = _settles()
    fakes.gh_views[START_VIEW] = {"isDraft": is_draft, **OPEN}
    _, _, _, calls, _ = land_run(LAND, fakes)
    drafts = {m["to"]: m.get("draft") for m in _moves(calls)}
    assert drafts.pop("queued") == str(is_draft).lower()
    assert set(drafts.values()) == {None}


def test_a_line_out_of_the_turn_names_the_drain_since_the_landing_took_it(landing):
    ln, calls = landing()
    ln.ledger.drain_wait = 30
    for state in (State.QUEUED, State.HOLDING):
        ln.transitions.enter(state)
    ln.ledger.drain_wait = 90
    for state in (State.YIELDED, State.QUEUED, State.HOLDING, State.MERGED):
        ln.transitions.enter(state)
    ln.ledger.drain_wait = 130
    ln.transitions.enter(State.RESOLVING)
    drains = [(m["to"], m["drain"]) for m in _moves(calls) if "drain" in m]
    assert drains == [("yielded", "60"), ("resolving", "40")]


def test_the_line_into_testing_says_whether_the_holder_published_a_tip_since_its_take(
    landing,
):
    ln, calls = landing()
    for state in (State.QUEUED, State.HOLDING):
        ln.transitions.enter(state)
    next_grant.publish(ln, lambda *_: "", next_grant.Tip(HEAD, ("999",)))
    for state in (State.TESTING, State.YIELDED, State.QUEUED, State.HOLDING):
        ln.transitions.enter(state)
    ln.transitions.enter(State.TESTING)
    moves = _moves(calls)
    assert [m["tip"] for m in moves if m["to"] == "testing"] == ["true", "false"]
    assert [m.get("tip") for m in moves if m["to"] != "testing"] == [None] * 5


def test_a_landing_that_adopts_a_handed_over_turn_names_its_tip_and_drain(landing):
    # It enters no Holding: it holds the turn from Armed, with 20 s of drain inherited.
    ln, calls = landing()
    ln.ledger.drain_wait = 20
    ln.transitions.enter(State.ARMED)
    next_grant.publish(ln, lambda *_: "", next_grant.Tip(HEAD, ("999",)))
    for state in (State.TESTING, State.MERGING, State.MERGED):
        ln.transitions.enter(state)
    ln.ledger.drain_wait = 50
    ln.transitions.enter(State.RESOLVING)
    lines = {m["to"]: m for m in _moves(calls)}
    assert (lines["testing"]["tip"], lines["resolving"]["drain"]) == ("true", "30")


def test_a_landing_that_times_out_in_the_turn_ends_on_merge_timeout(land_run):
    fakes = _fakes([OPEN], await_ci=[(75, "pending")], checks=(1, 3))
    rc, out, _, calls, _ = land_run(LAND, fakes)
    assert rc == 75 and "VERDICT: merge-timeout" in out, out
    moves = _moves(calls)
    _assert_each_move_follows_the_last(moves, "merge-timeout")
    assert [m["to"] for m in moves] == [
        "armed",
        "queued",
        "holding",
        "testing",
        "verdict",
    ]
    # The record the deploy UI read while the landing waited: its state, entered when, and
    # the CI read's count, which comes after the state it belongs to.
    waiting = _records(calls)[-2]
    assert waiting["state"] == "testing" and waiting["verdict"] == ""
    assert waiting["since"] == float(moves[-2]["at"])
    assert waiting["progress"] == {"done": 1, "total": 3, "what": "checks finished"}


def test_writers_that_raise_leave_the_verdict_as_it_was(capsys):
    _, settled, settled_calls = _land(capsys, _settles())
    rc, out, calls = _land(capsys, _settles(), failing_writers=True)
    assert rc == 0
    assert _results(out) == _results(settled)
    assert "could not write PR #999's state record (no turn host)" in out
    # The first failure stops the record until the verdict, which is tried once all the same.
    tried = [json.loads(c[1][1])["state"] for c in calls if c[0] == "record"]
    assert tried == [_records(settled_calls)[0]["state"], "verdict"]


def _land(capsys, fakes: Fakes, failing_writers: bool = False):
    """One landing of PR 999 through `land._land`: its exit code, stdout and calls.

    With `failing_writers`, `tools.logger` raises always and the line raises on `record`.
    """
    tools, calls = build_tools(fakes)
    if failing_writers:
        line = tools.line
        assert line is not None

        def logger(text: str) -> None:
            raise OSError("logger: no syslog")

        def line_failing_on_record(op, *args):
            if op == "record":
                calls.append(("record", args, {}))
                raise OSError("no turn host")
            return line(op, *args)

        tools = replace(tools, logger=logger, line=line_failing_on_record)
    opts = Options(pr="999", primary=PRIMARY, arm_merge=True, await_merge=True)
    rc = land._land(opts, tools, build_classifier(fakes, calls), LAND)
    return rc, capsys.readouterr().out, calls


def _results(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("LAND-RESULT:")]
