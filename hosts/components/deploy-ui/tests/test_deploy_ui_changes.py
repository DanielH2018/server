"""The change view: one row per change, joined from the batch, the PR list and the landing.

The fan-out batch comes from the real `fanout.py board` over a manifest on disk, and the
landing from land_lib's own record writer, so each source is its owner's output.
"""

import contextlib
import io
import json
import subprocess
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib import line
from deploy_tools.land_lib.ledger import Ledger
from deploy_tools.land_lib.outcome import NEXT_LABELS, Cause, Ending, Next, Verdict
from dev.fanout_lib import batch_board
from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.transport import Tools

import deploy_ui
from deploy_ui_lib.deploy_ui_gates import MASTER_CI
from deploy_ui_lib.deploy_ui_reads import PR_LIMIT
from deploy_ui_lib.deploy_ui_writes import PROXY_KEY
from test_deploy_ui_states import StatusRun, _landing, make_config

NOW = 1_764_300_000.0
BRANCH = "worktree-fanout-10577"
KEY = "route-key-value"
# What the batch's host prints for `board_command`: the pipeline is in its land phase, so the
# unit is active and `.fanout/phase` still names the review that ran before it.
HOST_REPLY = (
    f"--- board 10577\nphase review\nphase_since {int(NOW - 600)}\n"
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

    def make(
        board_fails: tuple[int, str] | None = None,
        reply: str = HOST_REPLY,
        prs: Sequence[dict] = (PR_ROW,),
    ):
        def run(argv, **_kw):
            if argv[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps([*prs]), "")
            if argv[-2:] == ["scripts/dev/fanout.py", "board"]:
                if board_fails:
                    return subprocess.CompletedProcess(
                        argv, board_fails[0], "", board_fails[1]
                    )
                return _board(manifests, reply)
            return land_status(argv)

        creds = tmp_path / "creds"
        creds.mkdir(exist_ok=True)
        (creds / PROXY_KEY).write_text(KEY)
        cfg = make_config(
            tmp_path,
            credentials_dir=creds,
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
    # fact: docs/deploy/landing/deploy-page.md#Changes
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


def test_a_failed_batch_read_is_named_and_leaves_the_pr_row_is_flagged(
    make_app,
):
    # fact: docs/deploy/landing/deploy-page.md#Changes
    body = make_app(board_fails=(1, "manifest locked")).change_view.changes()
    assert "manifest locked" in body["batches_unavailable"]
    (row,) = body["changes"]
    assert (row["stage"], row["label"], row["batch"]) == (
        "waiting to land",
        "draft, CI none",
        None,
    )


def test_an_ended_landing_names_the_next_action_its_record_gives_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Changes
    _landing(
        _records(tmp_path), "4242", "daniel-server", [(State.TESTING, NOW - 400)]
    ).end(
        Verdict.DEFERRED,
        Ending(Cause.UPDATER_NOT_DUE, ("host:daniel-server",), Next.OPERATOR),
    )
    (row,) = make_app().change_view.changes()["changes"]
    assert (row["stage"], row["state"], row["next"], row["waits_on"]) == (
        "ended",
        "deferred",
        "operator",
        NEXT_LABELS[Next.OPERATOR],
    )
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    assert (row["tone"], row["needs_action"]) == ("warn", True)


def test_a_record_that_names_no_next_action_is_ruled_by_its_verdicts_tone_is_flagged(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    _landing(
        _records(tmp_path), "4242", "daniel-box", [(State.TESTING, NOW - 400)]
    ).end(Verdict.PR_CI_RED)
    (row,) = make_app().change_view.changes()["changes"]
    assert (row["next"], row["tone"], row["needs_action"]) == ("", "bad", True)


def test_a_landing_that_died_after_its_merge_waits_on_a_rerun_is_flagged(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    for pr, state, t_merged in (("78", State.MERGED, 1.0), ("79", State.TESTING, None)):
        died = Ledger(pr=pr, t_start=0.0, t_merged=t_merged)
        _landing(_records(tmp_path), pr, "daniel-box", [(state, NOW - 400)]).end(
            "aborted", died.ending(1)
        )
    app = _left_app(make_app, {"78": "MERGED"}, unpromoted_s=0)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["78"]["needs_action"]
    assert rows["78"]["waits_on"] == NEXT_LABELS[Next.RERUN]
    assert not rows["79"]["needs_action"]


def _left_app(
    make_app,
    states: dict[str, str],
    unpromoted_s: int,
    green: tuple[tuple[int, int], ...] = (),
):
    """An app whose GitHub names how each PR left the list and master's CI runs.

    `prod` lags by `unpromoted_s`. Master's newest run failed, and each run after it passed:
    `green` holds each one's seconds since its push and since it went green.
    """
    app = make_app()
    listed = app.run
    series = [
        {"metric": {"__name__": f"homelab_deploy_{name}"}, "value": [0, str(value)]}
        for name, value in (
            ("hold_active", 0),
            ("unpromoted_age_seconds", unpromoted_s),
            ("read_timestamp_seconds", NOW),
        )
    ]
    runs = [
        {
            "status": "completed",
            "conclusion": conclusion,
            "headSha": "8bc8c855ceee",
            "url": "u",
            "createdAt": datetime.fromtimestamp(NOW - pushed, UTC).isoformat(),
            "updatedAt": datetime.fromtimestamp(NOW - done, UTC).isoformat(),
        }
        for conclusion, pushed, done in [
            ("failure", 0, 0),
            *(("success", pushed, done) for pushed, done in green),
        ]
    ]

    def run(argv, **kw):
        if argv[:3] == ["gh", "pr", "view"] and "state" in argv:
            return subprocess.CompletedProcess(argv, 0, states.get(argv[3], "OPEN"), "")
        if tuple(argv) == MASTER_CI:
            return subprocess.CompletedProcess(argv, 0, json.dumps(runs), "")
        if argv[0] == "curl":
            answer = json.dumps({"data": {"result": series}})
            return subprocess.CompletedProcess(argv, 0, answer, "")
        return listed(argv, **kw)

    app.run = run
    return app


def _ended(
    tmp_path,
    pr: str,
    verdict: Verdict,
    ending: Ending,
    at: float = NOW - 400,
) -> None:
    """A landing of `pr` that ended `verdict` at `at`, its record naming `ending`."""
    _landing(_records(tmp_path), pr, "daniel-box", [(State.TESTING, at)]).end(
        verdict, ending
    )


HELD = Ending(Cause.PROMOTE_HELD, ("sonarr",), Next.WAIT_LANDING_CLEAR)
TIMED_OUT = Ending(Cause.PROMOTE_TIMEOUT, ("sonarr",), Next.FIX_AND_RERUN)
UNHEALTHY = Ending("", ("sonarr", "radarr"), Next.FIX_AND_RERUN)


def test_a_closed_pr_and_a_merged_one_prod_holds_need_nothing_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    _ended(tmp_path, "70", Verdict.PR_CI_RED, Ending("", (), Next.FIX_AND_RERUN))
    _ended(tmp_path, "71", Verdict.DEPLOY_FAILED, HELD)
    _ended(tmp_path, "73", Verdict.DEFERRED, TIMED_OUT)
    merged = {"70": "CLOSED", "71": "MERGED", "73": "MERGED"}
    # `prod` trails master after every merge, so the lag here is never zero.
    app = _left_app(make_app, merged, unpromoted_s=60)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["70"]["needs_action"] and "closed" in rows["70"]["waits_on"]
    for pr in ("71", "73"):
        assert not rows[pr]["needs_action"] and "promotion" in rows[pr]["waits_on"]


def test_a_reopened_pr_is_asked_about_again_once_a_newer_landing_fails_is_flagged(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    github = {"70": "CLOSED"}
    app = _left_app(make_app, github, unpromoted_s=0)
    app.land_status._cache_s = 0
    listed, asked = app.run, []

    def run(argv, **kw):
        if argv[:3] == ["gh", "pr", "view"] and "state" in argv:
            asked.append(argv[3])
        return listed(argv, **kw)

    app.run = run

    def row() -> dict:
        return {r["pr"]: r for r in app.change_view.changes()["changes"]}["70"]

    _ended(
        tmp_path,
        "70",
        Verdict.PR_CI_RED,
        Ending("", (), Next.FIX_AND_RERUN),
        NOW - 900,
    )
    assert not row()["needs_action"] and not row()["needs_action"]
    assert asked == ["70"]
    github["70"] = "MERGED"
    _ended(tmp_path, "70", Verdict.UNHEALTHY, UNHEALTHY)
    assert row()["needs_action"] and row()["needs_action"]
    assert asked == ["70", "70"]


def test_a_merged_ci_red_pr_clears_once_prod_holds_a_green_commit_pushed_after_its_merge_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    entered = [(State.MERGED, NOW - 600), (State.MASTER_CI, NOW - 400)]
    _landing(_records(tmp_path), "74", "daniel-box", entered).end(
        Verdict.CI_RED, Ending("", ("sonarr",), Next.WAIT_LANDING_CLEAR)
    )
    app = _left_app(make_app, {"74": "MERGED"}, 0, ((300, 100),))
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["74"]["needs_action"] and "pushed after" in rows["74"]["waits_on"]


def test_a_merged_pr_that_came_up_unhealthy_keeps_its_flag_though_prod_holds_it_is_flagged(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    _ended(tmp_path, "72", Verdict.UNHEALTHY, UNHEALTHY)
    _ended(
        tmp_path, "75", Verdict.SETTLED, Ending("", ("sonarr",), Next.DONE), NOW - 100
    )
    app = _left_app(make_app, {"72": "MERGED"}, 0, ((300, 200),))
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert rows["72"]["needs_action"] and rows["72"]["tone"] == "bad"


def test_a_merged_unhealthy_pr_clears_once_a_later_landing_of_its_tags_settles_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    _ended(tmp_path, "72", Verdict.UNHEALTHY, UNHEALTHY)
    settled = Ending("", ("radarr", "sonarr", "lidarr"), Next.DONE)
    _ended(tmp_path, "75", Verdict.SETTLED, settled, NOW - 100)
    app = _left_app(make_app, {"72": "MERGED"}, unpromoted_s=0)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["72"]["needs_action"] and "#75" in rows["72"]["waits_on"]


def test_an_unhealthy_pr_clears_once_a_later_landing_settles_the_tag_that_failed_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    radarr_down = replace(UNHEALTHY, failed=("radarr",))
    _ended(tmp_path, "72", Verdict.UNHEALTHY, radarr_down)
    settled = Ending("", ("radarr",), Next.DONE)
    _ended(tmp_path, "75", Verdict.SETTLED, settled, NOW - 100)
    app = _left_app(make_app, {"72": "MERGED"}, unpromoted_s=0)
    rows = {r["pr"]: r for r in app.change_view.changes()["changes"]}
    assert not rows["72"]["needs_action"] and "#75" in rows["72"]["waits_on"]


def test_a_landed_change_the_pr_list_dropped_gets_its_title_and_needs_nothing_is_clean(
    tmp_path, make_app
):
    # fact: docs/deploy/landing/deploy-page.md#Changes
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


def test_a_pr_list_at_its_limit_keeps_its_rows_and_says_it_was_cut_is_flagged(
    make_app,
):
    prs = [{**PR_ROW, "number": n, "headRefName": f"b{n}"} for n in range(PR_LIMIT)]
    changes = make_app(prs=prs).change_view.changes()
    assert changes["prs_unavailable"] == f"only the newest {PR_LIMIT} were read"
    assert len(changes["changes"]) >= PR_LIMIT
