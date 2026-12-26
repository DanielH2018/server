"""The operator's dismissal of a row whose open action is an apply by hand."""

import json
import shutil
import subprocess

import pytest
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.outcome import Cause, Ending, Next, Verdict

from deploy_ui_lib import deploy_ui_states as states
from deploy_ui_lib.deploy_ui_dismissals import FILE_NAME
from deploy_ui_lib.deploy_ui_writes import KEY_HEADER
from test_deploy_ui_changes import KEY, NOW, _left_app, _records
from test_deploy_ui_changes import make_app  # noqa: F401 (the fixture, found by name)
from test_deploy_ui_page_js import page_eval
from test_deploy_ui_states import _landing

HEADERS = {"X-Deploy-UI": "1", "Content-Type": "application/json", KEY_HEADER: KEY}
BY_HAND = Ending("", ("claude-agent",), Next.APPLY_BY_HAND)
SOAK_FAILED = Ending(Cause.SOAK_FAILED, ("tft-assistant",), Next.OPERATOR)
# Two hours ago, past `FINISHED_S`, so a row that read as finished would leave the table.
ENDED = NOW - 7200

node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _ended(tmp_path, pr: str, at: float, verdict: Verdict, ending: Ending) -> None:
    _landing(_records(tmp_path), pr, "daniel-box", [(State.MERGED, at)]).end(
        verdict, ending
    )


def _app(build, status_fails: bool = False):
    """The daemon, its GitHub naming PRs 77 and 76 merged; a fresh one is a restart."""
    app = _left_app(build, {"77": "MERGED", "76": "MERGED"}, 0)
    if status_fails:
        listed = app.run

        def run(argv, **kw):
            if tuple(argv) == states.STATUS:
                return subprocess.CompletedProcess(argv, 1, "", "no /proc/locks")
            return listed(argv, **kw)

        app.run = run
    return app


def _row(app, pr: str = "77") -> dict:
    return {r["pr"]: r for r in app.change_view.changes()["changes"]}[pr]


def _press(app, path: str, key: str) -> tuple[int, str]:
    return app.post(path, HEADERS, json.dumps({"landing": key}))


@pytest.fixture
def by_hand(tmp_path, request):
    """PR 77's landing, ended needs-manual-apply two hours ago, and a builder of the daemon."""
    build = request.getfixturevalue("make_app")
    _ended(tmp_path, "77", ENDED, Verdict.NEEDS_MANUAL_APPLY, BY_HAND)
    return build


def test_a_dismissed_row_needs_nothing_and_stays_until_restored_is_clean(by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    key = _row(app)["dismiss"]
    assert _row(app)["needs_action"] and key
    assert _press(app, "/api/dismiss", key)[0] == 200
    dismissed = _row(app)
    assert not dismissed["needs_action"] and not dismissed["finished"]
    assert dismissed["dismissed_at"] == NOW and dismissed["dismiss"] == key
    assert _press(app, "/api/restore", key)[0] == 200
    restored = _row(app)
    assert restored["needs_action"] and restored["dismissed_at"] is None


def test_a_dismissal_survives_a_daemon_restart_is_clean(by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    _press(app, "/api/dismiss", _row(app)["dismiss"])
    assert not _row(_app(by_hand))["needs_action"]


def test_a_later_landing_of_the_same_pr_shows_its_flag_again_is_flagged(
    tmp_path, by_hand
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    app = _app(by_hand)
    _press(app, "/api/dismiss", _row(app)["dismiss"])
    _ended(tmp_path, "77", NOW - 600, Verdict.NEEDS_MANUAL_APPLY, BY_HAND)
    again = _app(by_hand)
    assert _row(again)["needs_action"] and _row(again)["dismissed_at"] is None
    assert json.loads((tmp_path / "logs" / FILE_NAME).read_text()) == {}


def test_only_a_landing_waiting_on_an_apply_by_hand_is_dismissed_is_flagged(
    tmp_path, by_hand
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    _ended(tmp_path, "76", ENDED, Verdict.DEPLOY_FAILED, SOAK_FAILED)
    app = _app(by_hand)
    soak = _row(app, "76")
    assert soak["needs_action"] and not soak["dismiss"]
    key = _row(app)["dismiss"].replace("77.", "76.", 1)
    assert _press(app, "/api/dismiss", key)[0] == 409
    assert _press(app, "/api/restore", _row(app)["dismiss"])[0] == 409
    assert app.post("/api/dismiss", {}, json.dumps({"landing": key}))[0] == 403
    assert _row(app, "76")["needs_action"] and _row(app)["needs_action"]


def test_a_dismiss_for_a_row_that_carries_none_is_refused_is_flagged(tmp_path, by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    key = _row(_app(by_hand))["dismiss"]
    closed = _left_app(by_hand, {"77": "CLOSED"}, 0)
    assert key not in {r["dismiss"] for r in closed.change_view.changes()["changes"]}
    assert _press(closed, "/api/dismiss", key)[0] == 409
    assert not (tmp_path / "logs" / FILE_NAME).exists()


def test_a_dismiss_before_any_changes_read_is_taken_is_clean(by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    key = _row(_app(by_hand))["dismiss"]
    restarted = _app(by_hand)
    assert _press(restarted, "/api/dismiss", key)[0] == 200
    assert _row(restarted)["dismissed_at"] == NOW


def test_a_partial_status_read_drops_no_dismissal_is_flagged(tmp_path, by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    _press(app, "/api/dismiss", _row(app)["dismiss"])
    (record,) = _records(tmp_path).glob("77.*.state")
    record.chmod(0)
    try:
        partial = _app(by_hand).change_view.changes()
    finally:
        record.chmod(0o644)
    assert partial["landings_unavailable"]
    assert "77" not in {r["pr"] for r in partial["changes"]}
    assert not _row(_app(by_hand))["needs_action"]


def test_a_prune_the_daemon_cannot_write_is_named_is_flagged(tmp_path, by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    expired = {_row(app)["dismiss"]: NOW, "70.daniel-box.1.0": NOW}
    (tmp_path / "logs").mkdir(exist_ok=True)
    (tmp_path / "logs" / FILE_NAME).write_text(json.dumps(expired))
    (tmp_path / "logs" / f".{FILE_NAME}.tmp").mkdir()
    body = app.change_view.changes()
    assert FILE_NAME in body["dismissals_unavailable"]
    assert not {r["pr"]: r for r in body["changes"]}["77"]["needs_action"]


def test_an_unreadable_store_keeps_every_flag_is_flagged(tmp_path, by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    _press(app, "/api/dismiss", _row(app)["dismiss"])
    (tmp_path / "logs" / FILE_NAME).write_text("not json")
    assert _row(app)["needs_action"]
    assert FILE_NAME in app.change_view.changes()["dismissals_unavailable"]


def test_a_dismissal_the_daemon_cannot_store_is_refused_is_flagged(tmp_path, by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    (tmp_path / "logs").write_text("a file where the state dir goes")
    app = _app(by_hand)
    status, said = _press(app, "/api/dismiss", _row(app)["dismiss"])
    assert status == 503 and FILE_NAME in said
    assert _row(app)["needs_action"]


def test_a_failed_status_read_drops_no_dismissal_is_flagged(by_hand):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    app = _app(by_hand)
    key = _row(app)["dismiss"]
    _press(app, "/api/dismiss", key)
    failing = _app(by_hand, status_fails=True)
    failing.change_view.changes()
    assert _press(failing, "/api/dismiss", key)[0] == 503
    assert not _row(_app(by_hand))["needs_action"]


@node
def test_a_by_hand_row_carries_dismiss_and_a_dismissed_one_restore_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    row = {
        "pr": "77",
        "title": "",
        "label": "needs-manual-apply",
        "tone": "warn",
        "in_state_s": 60,
        "waits_on": "an apply by hand",
        "needs_action": True,
        "dismiss": "77.daniel-box.1.5",
        "dismissed_at": None,
    }
    press = "onclick=\"post('/api/dismiss',{landing:this.dataset.k})\">dismiss</button>"
    html = page_eval(f"attention({json.dumps({'changes': [row]})})")
    assert f'data-k="{row["dismiss"]}" {press}' in html
    dismissed = row | {"needs_action": False, "dismissed_at": 1}
    shown = page_eval(f"dismissCtl({json.dumps(dismissed)})")
    assert ">restore</button>" in shown and "dismissed" in shown
    assert page_eval(f"dismissCtl({json.dumps(row | {'dismiss': ''})})") == ""
