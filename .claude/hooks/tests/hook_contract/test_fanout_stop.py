#!/usr/bin/env python3
"""Tests for the fan-out Stop hook.

The hook blocks a headless fan-out session from stopping on a progress report, at most three
times per batch, and stays silent outside a fan-out worktree. Each rule is a block/allow pair:
a hook that blocks everything and one that blocks nothing look the same from one side.

Run: uv run pytest .claude/hooks/tests/hook_contract/test_fanout_stop.py
"""

import io
import json
import shutil

import pytest

from _hook_testing import batch_worktree, load_hook, parse_payload
from dev.fanout_lib import status

_mod = load_hook("fanout-stop")

PROGRESS = "Tests pass. Next I will open the PR."
FINISHED = "Opened https://github.com/DanielH2018/server/pull/2900 and landed it."


def _lock(root, reason):
    admin = root.parent.parent.parent / ".git" / "worktrees" / root.name
    admin.mkdir(parents=True)
    (admin / "locked").write_text(f"{reason}\n")


def _stop(cwd, message):
    return _mod.decide(
        parse_payload({"cwd": str(cwd), "last_assistant_message": message})
    )


def test_the_same_progress_report_outside_a_fanout_tree_is_allowed(tmp_path):
    assert _stop(tmp_path, PROGRESS) is None
    assert not (tmp_path / ".fanout").exists()


def test_a_blocker_line_is_allowed_but_the_same_words_mid_sentence_are_not(tmp_path):
    root = batch_worktree(tmp_path)
    assert (
        _stop(root, "Summary so far.\nneeds input: which host owns the apply?") is None
    )
    assert _stop(root, "Summary.\nfailed: the render test needs a live cluster") is None
    assert _stop(root, "The render step failed: retrying it next.") is not None


def test_it_blocks_three_times_then_lets_the_session_stop(tmp_path):
    root = batch_worktree(tmp_path)
    reasons = [_stop(root, PROGRESS) for _ in range(5)]
    assert [r is not None for r in reasons] == [True, True, True, False, False]
    assert (root / ".fanout" / "stop-blocks").read_text().strip() == "3"


def test_a_batch_that_deleted_its_fanout_dir_is_still_blocked_while_launch_holds_its_lock(
    tmp_path,
):
    root = batch_worktree(tmp_path, name="fanout-12640")
    _lock(root, "fanout-12640")
    shutil.rmtree(root / ".fanout")
    assert _stop(root, PROGRESS) is not None
    assert (root / ".fanout" / "stop-blocks").read_text().strip() == "1"


@pytest.mark.parametrize("reason", [None, "coordinator: project Backlog fan-out"])
def test_a_fanout_named_session_with_no_brief_and_no_launch_lock_is_not_blocked(
    tmp_path, reason
):
    root = batch_worktree(tmp_path, name="fanout-actions-issues-794399")
    if reason:
        _lock(root, reason)
    (root / ".fanout" / "brief.md").unlink()
    assert _stop(root, PROGRESS) is None


def test_a_cwd_below_the_worktree_root_still_finds_the_marker(tmp_path):
    root = batch_worktree(tmp_path)
    sub = root / "scripts" / "dev"
    sub.mkdir(parents=True)
    assert _stop(sub, PROGRESS) is not None
    assert (root / ".fanout" / "stop-blocks").exists()


def test_main_emits_a_block_decision_on_stdout(tmp_path):
    root = batch_worktree(tmp_path)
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

    The hook copies the patterns, so a Stop loads no `fanout_lib` module. This holds the
    copies equal.
    """
    assert _mod.PR_URL.pattern == status.PR_URL.pattern
    assert _mod.PR_URL.flags == status.PR_URL.flags
    assert _mod.BLOCKER.pattern == status.BLOCKER.pattern
    assert _mod.BLOCKER.flags == status.BLOCKER.flags


def test_a_review_phase_may_stop_on_its_json_but_the_same_text_outside_one_is_blocked(
    tmp_path,
):
    """The reviewer's final message is structured JSON with no PR URL to give."""
    root = batch_worktree(tmp_path)
    (root / ".fanout" / "phase").write_text("review\n")
    assert _stop(root, '{"summary": "sound", "findings": []}') is None
    assert _stop(batch_worktree(tmp_path / "other"), '{"findings": []}') is not None


def test_the_worktrees_copy_stands_down_while_the_pipeline_runs_its_own_and_no_other_does(
    tmp_path,
):
    """The worktree's copy and the pipeline's snapshot both run on a server batch."""
    root = batch_worktree(tmp_path / "wt")
    in_tree = root / ".claude" / "hooks" / "fanout-stop.py"
    snapshot = tmp_path / "state" / ".claude" / "hooks" / "fanout-stop.py"
    assert not _mod.stands_down(root, in_tree)
    (root / _mod.OWN_COPY).write_text(f"{snapshot}\n")
    assert _mod.stands_down(root, in_tree)
    assert not _mod.stands_down(root, snapshot)
