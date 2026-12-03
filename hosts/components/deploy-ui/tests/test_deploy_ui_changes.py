"""The change view: one row per change, joined from the batch, the PR list and the landing.

The fan-out batch comes from the real `fanout.py board` over a manifest on disk, and the
landing from land_lib's own record writer, so each source is its owner's output.
"""

import contextlib
import io
import json
import subprocess
from pathlib import Path

import pytest
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib import line
from deploy_tools.land_lib.outcome import NEXT_LABELS, Next
from dev.fanout_lib import batch_board
from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.transport import Tools
from lib.exit_codes import USAGE_ERROR

import deploy_ui
from deploy_ui_lib import deploy_ui_changes as changes
from test_deploy_ui_states import StatusRun, _landing

NOW = 1_764_300_000.0
BRANCH = "worktree-fanout-10577"
# What the batch's host prints for `board_command`: the pipeline is in its land phase, so the
# unit is active and `.fanout/phase` still names the review that ran before it.
HOST_REPLY = (
    f"--- board 10577\nphase review\nphase_since {int(NOW - 600)}\nresult \n"
    "=== 10577\nActiveState=active\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
)
PR_ROW = {
    "number": 4242,
    "title": "The deploy UI follows a change",
    "headRefName": BRANCH,
    "isDraft": True,
    "statusCheckRollup": [],
    "createdAt": "2025-11-28T00:00:00Z",
}


def _board(manifests: Path, reply: str) -> subprocess.CompletedProcess:
    """`fanout.py board` run for real over `manifests`, its host answering `reply`."""
    host = lambda *_a, **_k: subprocess.CompletedProcess([], 0, reply, "")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = batch_board.main(["--manifest-root", str(manifests)], Tools(run=host))
    return subprocess.CompletedProcess([], rc, out.getvalue(), "")


@pytest.fixture
def make_app(tmp_path):
    (tmp_path / "proc_locks").write_text("")
    (tmp_path / "run_lock").mkdir()
    land_status = StatusRun(tmp_path / "run_lock")
    manifests = tmp_path / "fanout"
    manifests.mkdir()
    save(
        Manifest(
            "20251128T000000Z",
            "worktree-orch",
            [
                Batch(
                    "10577",
                    "daniel-box",
                    "/w/fanout-10577",
                    BRANCH,
                    "fanout-10577",
                    [10577],
                    "2025-11-27T23:00:00+00:00",
                )
            ],
        ),
        root=manifests,
    )

    def make(board_fails: tuple[int, str] | None = None):
        def run(argv, **_kw):
            if argv[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps([PR_ROW]), "")
            if argv[-2:] == ["scripts/dev/fanout.py", "board"]:
                if board_fails:
                    return subprocess.CompletedProcess(
                        argv, board_fails[0], "", board_fails[1]
                    )
                return _board(manifests, HOST_REPLY)
            return land_status(argv)

        cfg = deploy_ui.Config(
            repo=tmp_path,
            log_dir=tmp_path / "logs",
            bind="127.0.0.1",
            port=0,
            tree_lock=tmp_path / "tree.lock",
            proc_locks=tmp_path / "proc_locks",
            cli_log_dir=tmp_path / "cli",
            hostname="daniel-box",
            prom_url="https://prom",
        )
        return deploy_ui.App(cfg, run=run, now=lambda: NOW)

    return make


def _records(tmp_path) -> Path:
    return tmp_path / "run_lock" / line.DIR.name


def test_a_batch_its_pr_and_its_landing_are_one_row_in_the_landing_stage_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    _landing(
        _records(tmp_path),
        "4242",
        "daniel-box",
        [
            (State.QUEUED, NOW - 300),
            (State.HOLDING, NOW - 200),
            (State.TESTING, NOW - 90),
        ],
    )
    body = make_app().change_view.changes()
    assert body["batches_unavailable"] == ""
    (row,) = body["changes"]
    assert {
        k: row[k] for k in ("key", "title", "stage", "state", "label", "in_state_s")
    } == {
        "key": "pr:4242",
        "title": "The deploy UI follows a change",
        "stage": "landing",
        "state": "testing",
        "label": "Testing",
        "in_state_s": 90,
    }
    assert row["batch"] == {"id": "10577", "host": "daniel-box", "state": "running"}
    assert row["branch"] == BRANCH


def test_a_stepped_out_landing_waits_on_what_it_gave_the_turn_back_for_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    reason = "to wait in line for PR #77's serial landing to end"
    _landing(
        _records(tmp_path), "4242", "daniel-box", [(State.HOLDING, NOW - 200)]
    ).enter(State.YIELDED, reason)
    (row,) = make_app().change_view.changes()["changes"]
    assert (row["state"], row["waits_on"]) == (
        "yielded",
        f"the turn, which it gave back {reason}",
    )


def test_a_failed_batch_read_is_named_and_leaves_the_pr_row_is_flagged(
    make_app,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    body = make_app(board_fails=(1, "manifest locked")).change_view.changes()
    assert "manifest locked" in body["batches_unavailable"]
    (row,) = body["changes"]
    assert (row["stage"], row["label"], row["batch"]) == (
        "waiting to land",
        "draft, CI none",
        None,
    )


USAGE = "usage: fanout.py [-h] {place,probe}\nfanout.py: error: argument command: invalid choice: 'board'"


@pytest.mark.parametrize(("rc", "lags"), [(USAGE_ERROR, True), (1, False)])
def test_a_checkout_without_the_board_verb_is_named_lagging_not_unavailable_is_flagged(
    make_app, rc, lags
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    body = make_app(board_fails=(rc, USAGE)).change_view.changes()
    assert ("daniel-box: " in body["batches_lagging"]) is lags
    assert ("homelab-checkout-sync" in body["batches_lagging"]) is lags
    assert (body["batches_unavailable"] == "") is lags
    assert [r["batch"] for r in body["changes"]] == [None]


def test_an_ended_landing_names_the_next_action_its_land_result_gives_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    _landing(
        _records(tmp_path), "4242", "daniel-box", [(State.TESTING, NOW - 400)]
    ).end("pr-ci-red")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "land-20251128-120000.log").write_text(
        "VERDICT: pr-ci-red (PR #4242)\n"
        "LAND-RESULT: verdict=pr-ci-red cause=- exit=1 pr=4242 next=fix-and-rerun\n"
    )
    app = make_app()
    # The batch's board row carries no LAND-RESULT line, so the daemon's log index answers.
    (row,) = app.change_view.changes()["changes"]
    assert (row["stage"], row["state"], row["next"], row["waits_on"]) == (
        "ended",
        "pr-ci-red",
        "fix-and-rerun",
        NEXT_LABELS[Next.FIX_AND_RERUN],
    )
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    assert (row["tone"], row["needs_action"]) == ("bad", True)


def _left_app(make_app, states: dict[str, str], unpromoted_s: int):
    """An app whose GitHub names how each PR left the list, and whose `prod` lags by `unpromoted_s`."""
    app = make_app()
    listed = app.run
    series = [
        {"metric": {"__name__": f"homelab_deploy_{name}"}, "value": [0, str(value)]}
        for name, value in (
            ("hold_active", 0),
            ("unpromoted_age_seconds", unpromoted_s),
        )
    ]

    def run(argv, **kw):
        if argv[:3] == ["gh", "pr", "view"] and "state" in argv:
            return subprocess.CompletedProcess(argv, 0, states.get(argv[3], "OPEN"), "")
        if argv[0] == "curl":
            answer = json.dumps({"data": {"result": series}})
            return subprocess.CompletedProcess(argv, 0, answer, "")
        return listed(argv, **kw)

    app.run = run
    return app


def _failed(tmp_path, pr: str, verdict: str, next_action: Next) -> None:
    """A landing of `pr` that ended `verdict`, with the log that names its next action."""
    _landing(_records(tmp_path), pr, "daniel-box", [(State.TESTING, NOW - 400)]).end(
        verdict
    )
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / f"land{pr}-20251128-120000.log").write_text(
        f"VERDICT: {verdict} (PR #{pr})\n"
        f"LAND-RESULT: verdict={verdict} cause=- exit=1 pr={pr} next={next_action}\n"
    )


def test_a_closed_pr_and_a_merged_one_prod_holds_need_nothing_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    assert changes.PROMOTION_WAIT == Next.WAIT_LANDING_CLEAR
    _failed(tmp_path, "70", "pr-ci-red", Next.FIX_AND_RERUN)
    _failed(tmp_path, "71", "deploy-failed", Next.WAIT_LANDING_CLEAR)
    app = _left_app(make_app, {"70": "CLOSED", "71": "MERGED"}, unpromoted_s=0)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["70"]["needs_action"] and "closed" in rows["70"]["waits_on"]
    assert not rows["71"]["needs_action"] and "promotion" in rows["71"]["waits_on"]


def test_a_merged_pr_prod_does_not_hold_yet_still_needs_its_action_is_flagged(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    _failed(tmp_path, "71", "deploy-failed", Next.WAIT_LANDING_CLEAR)
    app = _left_app(make_app, {"71": "MERGED"}, unpromoted_s=1800)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["71"]["needs_action"]


def test_a_merge_awaiting_its_own_promotion_does_not_reflag_an_older_change_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    _failed(tmp_path, "71", "deploy-failed", Next.WAIT_LANDING_CLEAR)
    app = _left_app(make_app, {"71": "MERGED"}, unpromoted_s=60)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["71"]["needs_action"]


def test_a_merged_pr_that_came_up_unhealthy_keeps_its_flag_though_prod_holds_it_is_flagged(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Needs attention
    _failed(tmp_path, "72", "unhealthy", Next.FIX_AND_RERUN)
    app = _left_app(make_app, {"72": "MERGED"}, unpromoted_s=0)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["72"]["needs_action"] and rows["72"]["tone"] == "bad"


def test_a_landed_change_the_pr_list_dropped_gets_its_title_and_needs_nothing_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    _landing(
        _records(tmp_path), "77", "daniel-server", [(State.GRADING, NOW - 400)]
    ).end("settled")
    app = make_app()
    listed, views = app.run, []

    def run(argv, **kw):
        if argv[:3] == ["gh", "pr", "view"]:
            views.append(argv[3])
            return subprocess.CompletedProcess(argv, 0, "Landed earlier\n", "")
        return listed(argv, **kw)

    app.run = run
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["77"]["title"] == "Landed earlier" and not rows["77"]["needs_action"]
    assert rows["77"]["finished"]
    app.change_view.changes()
    assert views == ["77"]


def test_a_landing_past_its_merge_is_in_the_deploying_stage_is_clean(
    tmp_path, make_app
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    _landing(
        _records(tmp_path),
        "4242",
        "daniel-box",
        [(State.MERGING, NOW - 100), (State.MERGED, NOW - 20)],
    )
    (row,) = make_app().change_view.changes()["changes"]
    assert (row["stage"], row["state"], row["label"]) == (
        "deploying",
        "merged",
        "Merged",
    )


def test_the_changes_payload_names_every_stage_in_the_pipelines_order_is_clean(
    make_app,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Filtering and sorting the Changes table
    assert make_app().change_view.changes()["stages"] == [
        "implementation",
        "review",
        "waiting to land",
        "landing",
        "deploying",
        "ended",
    ]


def test_the_changes_payload_names_the_host_the_daemon_reads_batches_from_is_clean(
    make_app,
):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Filtering and sorting the Changes table
    assert make_app().change_view.changes()["hosts"] == ["daniel-box"]
