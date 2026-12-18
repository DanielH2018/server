#!/usr/bin/env python3
"""Tests for the fan-out Stop hook.

The hook blocks a headless fan-out session from stopping on a progress report, at most three
times per batch, and stays silent outside a fan-out worktree. Each rule is a block/allow pair:
a hook that blocks everything and one that blocks nothing look the same from one side.

Run: uv run pytest .claude/hooks/tests/hook_contract/test_fanout_stop.py
"""

import importlib.util
import io
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
from _hook_common import parse_payload
from deploy_tools.land_lib import detach
from dev.fanout_lib import status
from dev.fanout_lib.brief import ISSUES_HEADING, render_brief
from dev.findings_lib.issue_model import Issue, IssueState

_HOOK = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "fanout-stop.py",
)
_spec = importlib.util.spec_from_file_location("fanout_stop", _HOOK)
assert _spec and _spec.loader, "spec_from_file_location found no loader"
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

PROGRESS = "Tests pass. Next I will open the PR."
FINISHED = "Opened https://github.com/DanielH2018/server/pull/2900 and landed it."


LANDING_BRIEF = "# Fan-out batch\n./scripts/deploy_tools/land.sh --pr 1 --arm-merge\n"
LANDED = FINISHED + "\nVERDICT: settled"


def _fanout_tree(checkout, brief="# Fan-out batch\n", name="fanout-1"):
    root = checkout / ".claude" / "worktrees" / name
    (root / ".fanout").mkdir(parents=True)
    (root / ".fanout" / "brief.md").write_text(brief)
    return root


def _lock(root, reason):
    admin = root.parent.parent.parent / ".git" / "worktrees" / root.name
    admin.mkdir(parents=True)
    (admin / "locked").write_text(f"{reason}\n")


def _stop(cwd, message):
    return _mod.decide(
        parse_payload({"cwd": str(cwd), "last_assistant_message": message})
    )


def test_a_progress_report_in_a_fanout_tree_is_blocked_and_the_reason_names_the_open_item(
    tmp_path,
):
    reason = _stop(_fanout_tree(tmp_path), PROGRESS)
    assert reason and "neither a PR URL nor a line starting `needs input:`" in reason
    assert "1 of 3" in reason


def test_the_same_progress_report_outside_a_fanout_tree_is_allowed(tmp_path):
    assert _stop(tmp_path, PROGRESS) is None
    assert not (tmp_path / ".fanout").exists()


def test_a_final_message_carrying_a_pr_url_is_allowed(tmp_path):
    root = _fanout_tree(tmp_path)
    assert _stop(root, FINISHED) is None
    assert not (root / ".fanout" / "stop-blocks").exists()


def test_a_blocker_line_is_allowed_but_the_same_words_mid_sentence_are_not(tmp_path):
    root = _fanout_tree(tmp_path)
    assert (
        _stop(root, "Summary so far.\nneeds input: which host owns the apply?") is None
    )
    assert _stop(root, "Summary.\nfailed: the render test needs a live cluster") is None
    assert _stop(root, "The render step failed: retrying it next.") is not None


def test_it_blocks_three_times_then_lets_the_session_stop(tmp_path):
    root = _fanout_tree(tmp_path)
    reasons = [_stop(root, PROGRESS) for _ in range(5)]
    assert [r is not None for r in reasons] == [True, True, True, False, False]
    assert (root / ".fanout" / "stop-blocks").read_text().strip() == "3"


def test_a_batch_that_deleted_its_fanout_dir_is_still_blocked_while_launch_holds_its_lock(
    tmp_path,
):
    root = _fanout_tree(tmp_path, name="fanout-12640")
    _lock(root, "fanout-12640")
    shutil.rmtree(root / ".fanout")
    assert _stop(root, PROGRESS) is not None
    assert (root / ".fanout" / "stop-blocks").read_text().strip() == "1"


@pytest.mark.parametrize("reason", [None, "coordinator: project Backlog fan-out"])
def test_a_fanout_named_session_with_no_brief_and_no_launch_lock_is_not_blocked(
    tmp_path, reason
):
    root = _fanout_tree(tmp_path, name="fanout-actions-issues-794399")
    if reason:
        _lock(root, reason)
    (root / ".fanout" / "brief.md").unlink()
    assert _stop(root, PROGRESS) is None


def test_a_cwd_below_the_worktree_root_still_finds_the_marker(tmp_path):
    root = _fanout_tree(tmp_path)
    sub = root / "scripts" / "dev"
    sub.mkdir(parents=True)
    assert _stop(sub, PROGRESS) is not None
    assert (root / ".fanout" / "stop-blocks").exists()


def test_main_emits_a_block_decision_on_stdout(tmp_path):
    root = _fanout_tree(tmp_path)
    out = io.StringIO()
    payload = {"cwd": str(root), "last_assistant_message": PROGRESS}
    assert _mod.main(io.StringIO(json.dumps(payload)), out) == 0
    decision = json.loads(out.getvalue())
    assert decision["decision"] == "block"
    assert decision["reason"].startswith("[fanout-stop] This is a headless")

    quiet = io.StringIO()
    payload["last_assistant_message"] = FINISHED
    assert _mod.main(io.StringIO(json.dumps(payload)), quiet) == 0
    assert quiet.getvalue() == ""


def test_the_hook_and_status_read_the_same_patterns():
    """A stop the hook allows must read as `done` or `needs-input` in `status`, never `no-pr`.

    The hook copies the patterns because the hooks stay stdlib-only and cannot import
    `fanout_lib`. This holds the copies equal.
    """
    assert _mod.PR_URL.pattern == status.PR_URL.pattern
    assert _mod.PR_URL.flags == status.PR_URL.flags
    assert _mod.BLOCKER.pattern == status.BLOCKER.pattern
    assert _mod.BLOCKER.flags == status.BLOCKER.flags
    assert _mod.VERDICT.pattern == status.VERDICT.pattern
    assert _mod.VERDICT.flags == status.VERDICT.flags


def test_a_landing_batch_that_names_a_pr_but_no_verdict_is_blocked(tmp_path):
    """On daniel-box `gh pr create` returning is not the finish the brief asks for."""
    root = _fanout_tree(tmp_path, LANDING_BRIEF)
    reason = _stop(root, FINISHED)
    assert reason and "no `VERDICT:` line" in reason
    # The clean half: the same message on a batch not told to land is a finish.
    assert _stop(_fanout_tree(tmp_path / "other"), FINISHED) is None


def test_a_landing_batch_is_allowed_once_a_verdict_exists(tmp_path):
    root = _fanout_tree(tmp_path, LANDING_BRIEF)
    assert _stop(root, LANDED) is None
    assert not (root / ".fanout" / "stop-blocks").exists()


def _land_log(root, text):
    logs = _mod.batch_log_dir(root)
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "land1.log").write_text(text)


def test_a_verdict_in_the_land_log_finishes_a_batch_that_reported_tersely(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(detach.LOG_ROOT_ENV, str(tmp_path / "landings"))
    root = _fanout_tree(tmp_path / "fanout-1", LANDING_BRIEF)
    _land_log(root, "deploying...\nVERDICT: settled\n")
    assert _stop(root, FINISHED) is None
    # The rejecting half: a log with no verdict in it leaves the batch owing one.
    other = _fanout_tree(tmp_path / "fanout-2", LANDING_BRIEF)
    _land_log(other, "deploying...\n")
    assert _stop(other, FINISHED) is not None


@pytest.mark.parametrize(
    "worktree",
    [
        "/home/ubuntu/server/.claude/worktrees/fanout-4602",
        "/home/ubuntu/.local/share/chezmoi/.claude/worktrees/fanout-4602",
    ],
)
def test_the_hook_reads_the_directory_the_landing_writes_to(worktree):
    """The hook cannot import `detach`, so this holds its copy of `batch_log_path` equal."""
    assert _mod.batch_log_path(Path(worktree)) == detach.batch_log_path(worktree)


@pytest.mark.parametrize("kind", ["symlink", "foreign-owner"])
def test_a_log_directory_that_is_not_ours_is_refused_not_read(
    kind, tmp_path, monkeypatch
):
    monkeypatch.setenv(detach.LOG_ROOT_ENV, str(tmp_path / "landings"))
    root = _fanout_tree(tmp_path / "fanout-1", LANDING_BRIEF)
    logs = _mod.batch_log_path(root)
    logs.parent.mkdir(parents=True)
    if kind == "symlink":
        planted = tmp_path / "planted"
        planted.mkdir()
        (planted / "land1.log").write_text("VERDICT: settled\n")
        logs.symlink_to(planted)
    else:
        logs.mkdir()
        (logs / "land1.log").write_text("VERDICT: settled\n")
        monkeypatch.setattr(os, "geteuid", lambda: os.stat(logs).st_uid + 1)
    reason = _stop(root, FINISHED)
    assert reason and "not a directory this user owns" in reason


def test_a_landing_batch_may_still_stop_on_a_blocker_line(tmp_path):
    """A blocker is a finish on either host; the verdict rule must not trap one."""
    root = _fanout_tree(tmp_path, LANDING_BRIEF)
    assert _stop(root, "needs input: master CI is red") is None


def test_the_landing_marker_is_a_line_the_real_daniel_box_brief_carries():
    """Non-vacuity: a reworded brief would silently stop the hook asking for a verdict."""
    issues = [Issue(1, "one", IssueState.OPEN, body="body")]
    box = render_brief(issues, "daniel-box", "1", [])
    server = render_brief(issues, "daniel-server", "1", [])
    assert _mod.LANDING_MARKER in box
    assert _mod.LANDING_MARKER not in server


def test_a_review_phase_may_stop_on_its_json_but_the_same_text_outside_one_is_blocked(
    tmp_path,
):
    """The reviewer's final message is structured JSON with no PR URL to give."""
    root = _fanout_tree(tmp_path)
    (root / ".fanout" / "phase").write_text("review\n")
    assert _stop(root, '{"summary": "sound", "findings": []}') is None
    assert _stop(_fanout_tree(tmp_path / "other"), '{"findings": []}') is not None


def test_a_review_batch_owes_no_verdict_in_any_phase(tmp_path):
    # Its pipeline runs land.sh itself, so the apply phase it resumes finishes on the PR URL.
    issues = [Issue(1, "one", IssueState.OPEN, body="body")]
    brief = render_brief(issues, "daniel-box", "1", [], review=True)
    root = _fanout_tree(tmp_path, brief)
    for running in ("implement", "file", "apply"):
        (root / ".fanout" / "phase").write_text(f"{running}\n")
        assert _stop(root, FINISHED) is None
    landing = render_brief(issues, "daniel-box", "1", [])
    assert _stop(_fanout_tree(tmp_path / "landing", landing), FINISHED) is not None


def test_land_sh_quoted_in_the_issue_text_owes_no_verdict(tmp_path):
    quoting = Issue(
        1, "one", IssueState.OPEN, body="./scripts/deploy_tools/land.sh --pr 9457"
    )
    for brief in (
        render_brief([quoting], "daniel-box", "1", [], review=True),
        render_brief([quoting], "daniel-server", "1", []),
    ):
        root = _fanout_tree(tmp_path / str(len(brief)), brief)
        assert _stop(root, FINISHED) is None
    landing = render_brief([quoting], "daniel-box", "1", [])
    assert _stop(_fanout_tree(tmp_path / "landing", landing), FINISHED) is not None


def test_the_hook_splits_the_brief_at_the_heading_the_renderer_writes():
    assert _mod.ISSUES_HEADING == ISSUES_HEADING


def test_a_landing_brief_owes_no_verdict_once_a_pipeline_phase_runs(tmp_path):
    root = _fanout_tree(tmp_path, LANDING_BRIEF)
    (root / ".fanout" / "phase").write_text("implement\n")
    assert _stop(root, FINISHED) is None


def test_the_worktrees_copy_stands_down_while_the_pipeline_runs_its_own_and_no_other_does(
    tmp_path,
):
    """The worktree's copy and the pipeline's snapshot both run on a server batch."""
    root = _fanout_tree(tmp_path / "wt")
    in_tree = root / ".claude" / "hooks" / "fanout-stop.py"
    snapshot = tmp_path / "state" / ".claude" / "hooks" / "fanout-stop.py"
    assert not _mod.stands_down(root, in_tree)
    (root / _mod.OWN_COPY).write_text(f"{snapshot}\n")
    assert _mod.stands_down(root, in_tree)
    assert not _mod.stands_down(root, snapshot)
