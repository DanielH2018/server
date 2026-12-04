"""`clean` converges across passes, and a cleaned batch stays cleaned — Ruling 30.

Split from test_fanout_clean.py, then at 415 of a 500-line ceiling. The behaviour
under test is a two-pass sequence, so these drive `main` over a saved manifest rather than
`clean_one` directly.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_clean_convergence.py
"""

import json
import subprocess

from dev.fanout_lib.clean import (
    SWEEP_BUDGET_S,
    UNIT_ACTIVE,
    read_clean_result,
    remote_clean_command,
    sweep_runs,
)
from dev.fanout_lib.manifest import (
    SWEEP_KEPT_LIMIT,
    Batch,
    Manifest,
    path as manifest_path,
    retired_path,
    save,
)
from dev.fanout_lib.place import main
from _fanout_fakes import as_operator, fake_tools, ok
from dev.findings_lib.issue_model import Issue, IssueState

B1 = Batch("1", "daniel-box", "/w1", "worktree-fanout-1", "fanout-1", [1], "t")
B2 = Batch("2", "daniel-server", "/w2", "worktree-fanout-2", "fanout-2", [2], "t")
UNMERGED = "kept: /w2 worktree-fanout-2 not merged"


def _manifest(tmp_path, batches):
    manifest = Manifest("20260101T000010Z", "o", batches)
    save(manifest, root=tmp_path)
    return manifest


def _clean(tools, tmp_path, run_id):
    return main(["clean", run_id, "--manifest-root", str(tmp_path)], tools)


def test_the_absent_tree_case_is_answered_before_the_interpreter_is_needed():
    """F1: the script the `uv run` leg invokes lives inside the worktree the first pass deleted."""
    cmd = as_operator(remote_clean_command(B1))
    assert cmd.index("if [ ! -e /w1/.git ]") < cmd.index("uv run")
    # The three outcomes of a gone tree, in the order the chain tests them.
    assert cmd.count('echo "removed: /w1 (already gone)"') == 2
    assert 'echo "kept: /w1 — branch worktree-fanout-1 unmerged, tree gone"' in cmd
    assert 'echo "kept: /w1 — branch worktree-fanout-1 not deleted"' in cmd
    # Never `removed:` while the branch survives: the delete gates the echo.
    assert (
        "git -C /home/ubuntu/server branch -D worktree-fanout-1 >/dev/null 2>&1 && "
        'echo "removed: /w1 (already gone)"' in cmd
    )


def test_the_merged_test_asks_the_forge_because_this_repo_squash_merges():
    """Ruling 36: ancestry exits 1 for a squashed branch, so it cannot decide this."""
    cmd = as_operator(remote_clean_command(B1))
    assert "merge-base" not in cmd
    assert (
        "heads=$(cd /home/ubuntu/server && gh pr list --state merged "
        "--head worktree-fanout-1 --json headRefOid --jq '.[].headRefOid' 2>/dev/null"
        in cmd
    )
    # The merged PR's head SHA must equal this branch's tip: names are reused, so a name match would
    # delete unlanded work.
    assert (
        "tip=$(git -C /home/ubuntu/server rev-parse refs/heads/worktree-fanout-1 "
        "2>/dev/null)" in cmd
    )
    assert '| grep -c -x "${tip:-none}")' in cmd
    assert cmd.index("tip=$(git") < cmd.index("gh pr list")
    # A gh that is missing or offline answers nothing, which must read as zero.
    assert "case \"${merged}\" in ''|*[!0-9]*) merged=0;; esac" in cmd
    assert cmd.index("merged=0;; esac") < cmd.index('if [ "${merged}" -gt 0 ]')


def test_the_gone_tree_branch_deregisters_only_its_own_worktree():
    """Scoped to this batch's path, where Ruling 37 swept the whole repo.

    `worktree remove` refuses a locked tree, so the launch lock is released first — the same
    ordering Ruling 37's prune needed for the same reason.
    """
    cmd = as_operator(remote_clean_command(B1))
    assert "worktree prune" not in cmd
    assert (
        "git -C /home/ubuntu/server worktree unlock /w1 2>/dev/null; "
        "git -C /home/ubuntu/server worktree remove --force /w1 2>/dev/null || true;"
        in cmd
    )
    # Inside the gone-tree branch — not on the path that still has a tree for `clean-one`.
    assert cmd.index("worktree remove") < cmd.index("else snap=$(mktemp -d)")
    # git refuses `branch -D` while a registration holds the branch, so remove the worktree first.
    assert cmd.index("worktree remove") < cmd.index("branch -D worktree-fanout-1")


def test_a_second_pass_makes_no_remote_call_for_a_batch_already_removed(tmp_path):
    """The convergence F1 says is impossible: pass one removes 1, pass two removes 2."""
    manifest = _manifest(tmp_path, [B1, B2])
    first, _calls = fake_tools(
        answers={"daniel-box": ok("removed: /w1"), "daniel-server": ok(UNMERGED)}
    )
    assert _clean(first, tmp_path, manifest.run_id) == 0
    assert manifest_path(manifest.run_id, tmp_path).exists()
    written = json.loads(manifest_path(manifest.run_id, tmp_path).read_text())
    assert written["batches"][0]["removed_at"]
    assert written["batches"][1]["removed_at"] is None

    second, calls = fake_tools(answers={"daniel-server": ok("removed: /w2")})
    assert _clean(second, tmp_path, manifest.run_id) == 0
    # Batch 1 costs no ssh at all the second time: the manifest remembers it.
    assert [host for host, _cmd, _stdin in calls.calls] == ["daniel-server"]
    assert not manifest_path(manifest.run_id, tmp_path).exists()
    retired = json.loads(retired_path(manifest.run_id, tmp_path).read_text())
    assert all(b["removed_at"] for b in retired["batches"])


def test_a_batch_removed_earlier_is_named_rather_than_silently_skipped(
    tmp_path, capsys
):
    cleaned = Batch(
        "1", "daniel-box", "/w1", "b1", "u1", [1], "t", "2026-09-10T12:00:00+00:00"
    )
    manifest = _manifest(tmp_path, [cleaned, B2])
    tools, _calls = fake_tools(answers={"daniel-server": ok("removed: /w2")})
    assert _clean(tools, tmp_path, manifest.run_id) == 0
    out = capsys.readouterr().out
    assert "1 on daniel-box: removed earlier (2026-09-10T12:00:00+00:00)" in out


def test_an_unreachable_host_is_a_failure_not_a_kept_tree(tmp_path, capsys):
    """F7: `kept` sends the operator to wait for a merge that already happened."""
    manifest = _manifest(tmp_path, [B2])
    refused = subprocess.CompletedProcess(
        [], 255, stdout="", stderr="ssh: connect to host daniel-server port 22: refused"
    )
    tools, _calls = fake_tools(answers={"daniel-server": refused})
    assert _clean(tools, tmp_path, manifest.run_id) == 1
    assert manifest_path(manifest.run_id, tmp_path).exists()
    out = capsys.readouterr().out
    assert "2 on daniel-server: clean failed (exit 255): ssh: connect" in out
    assert "clean failed for 2 — see above" in out
    assert "re-run clean once merged" not in out


def test_a_traceback_is_reported_by_its_exception_line_not_its_header():
    """The header is the one traceback line that names nothing."""
    stderr = (
        "warning: `VIRTUAL_ENV` does not match the project environment\n"
        "Traceback (most recent call last):\n"
        '  File "/w2/scripts/dev/fanout.py", line 1, in <module>\n'
        "    main()\n"
        "subprocess.CalledProcessError: Command '['git', 'status']' returned 128.\n"
        "\n"
    )
    died = subprocess.CompletedProcess([], 1, stdout="", stderr=stderr)
    assert read_clean_result(died) == (
        "failed",
        "clean failed (exit 1): subprocess.CalledProcessError: "
        "Command '['git', 'status']' returned 128.",
    )


def test_a_plain_multi_line_error_is_still_reported_by_its_first_line():
    """Without a traceback header the first line is the cause, e.g. ssh's refusal."""
    stderr = "ssh: connect to host daniel-server port 22: refused\nretrying later\n"
    refused = subprocess.CompletedProcess([], 255, stdout="", stderr=stderr)
    assert read_clean_result(refused) == (
        "failed",
        "clean failed (exit 255): ssh: connect to host daniel-server port 22: refused",
    )


def test_a_kept_verdict_stays_exit_zero(tmp_path):
    """The leg spoke, so its verdict stands whatever the exit status."""
    manifest = _manifest(tmp_path, [B2])
    spoke = subprocess.CompletedProcess([], 1, stdout=UNMERGED, stderr="")
    tools, _calls = fake_tools(answers={"daniel-server": spoke})
    assert _clean(tools, tmp_path, manifest.run_id) == 0
    assert manifest_path(manifest.run_id, tmp_path).exists()


def test_the_sweep_retires_a_landed_run_and_keeps_an_unmerged_one(tmp_path):
    """The unattended sweep records a removal the way `place clean` does."""
    landed = save(Manifest("20260101T000010Z", "o", [B1]), root=tmp_path)
    unmerged = save(Manifest("20260101T000020Z", "o", [B2]), root=tmp_path)
    tools, _calls = fake_tools(
        answers={"daniel-box": ok("removed: /w1"), "daniel-server": ok(UNMERGED)}
    )
    lines = []
    sweep_runs(tools, frozenset(), lines.append, root=tmp_path)
    assert not landed.exists()
    assert json.loads(retired_path("20260101T000010Z", tmp_path).read_text())[
        "batches"
    ][0]["removed_at"]
    assert unmerged.exists()
    assert f"clean 20260101T000020Z: 2 on daniel-server: {UNMERGED}" in lines


def test_the_sweep_runs_no_leg_for_an_open_pr_branch_and_keeps_its_run(tmp_path):
    manifest = _manifest(tmp_path, [B1, B2])
    tools, calls = fake_tools(answers={"daniel-box": ok("removed: /w1")})
    sweep_runs(tools, frozenset({B2.branch}), lambda line: None, root=tmp_path)
    assert [host for host, _cmd, _stdin in calls.calls] == ["daniel-box"]
    assert manifest_path(manifest.run_id, tmp_path).exists()


def test_the_sweep_stops_at_its_budget_newest_run_first(tmp_path):
    save(Manifest("20260101T000010Z", "o", [B1]), root=tmp_path)
    save(Manifest("20260101T000020Z", "o", [B2]), root=tmp_path)
    tools, calls = fake_tools(answers={"daniel-server": ok("removed: /w2")})
    ticks = iter([0.0, 0.0, 0.0, SWEEP_BUDGET_S])
    lines = []
    sweep_runs(
        tools, frozenset(), lines.append, root=tmp_path, clock=lambda: next(ticks)
    )
    assert [host for host, _cmd, _stdin in calls.calls] == ["daniel-server"]
    assert lines[-1].startswith("clean sweep: out of time at run 20260101T000010Z")


def _sweep(tools, open_branches, tmp_path):
    lines = []
    sweep_runs(tools, frozenset(open_branches), lines.append, root=tmp_path)
    return lines


def test_the_sweep_stops_a_batch_kept_with_the_same_line_and_says_so_once(tmp_path):
    _manifest(tmp_path, [B2])
    tools, calls = fake_tools(answers={"daniel-server": ok(UNMERGED)})
    said = [_sweep(tools, (), tmp_path) for _ in range(SWEEP_KEPT_LIMIT + 2)]
    assert len(calls.calls) == SWEEP_KEPT_LIMIT
    stopped = [ln for lines in said for ln in lines if "runs no more legs" in ln]
    assert stopped == [
        f"clean 20260101T000010Z: 2 on daniel-server: kept by {SWEEP_KEPT_LIMIT} cleans "
        "in a row with the same line, so the sweep runs no more legs for it; read its "
        "unlanded commits, then `fanout.py place abandon 20260101T000010Z 2`"
    ]


def test_a_changed_kept_line_restarts_the_count(tmp_path):
    _manifest(tmp_path, [B2])
    tools, calls = fake_tools(answers={"daniel-server": ok(UNMERGED)})
    for _ in range(SWEEP_KEPT_LIMIT - 1):
        _sweep(tools, (), tmp_path)
    calls.answers["daniel-server"] = ok("kept: /w2 — tree has uncommitted changes")
    for _ in range(SWEEP_KEPT_LIMIT + 1):
        _sweep(tools, (), tmp_path)
    assert len(calls.calls) == (SWEEP_KEPT_LIMIT - 1) + SWEEP_KEPT_LIMIT


def test_an_open_pr_restarts_a_stopped_batch_so_its_merge_is_cleaned(tmp_path):
    manifest = _manifest(tmp_path, [B2])
    tools, calls = fake_tools(answers={"daniel-server": ok(UNMERGED)})
    for _ in range(SWEEP_KEPT_LIMIT + 1):
        _sweep(tools, (), tmp_path)
    assert len(calls.calls) == SWEEP_KEPT_LIMIT
    _sweep(tools, {B2.branch}, tmp_path)
    calls.answers["daniel-server"] = ok("removed: /w2")
    _sweep(tools, (), tmp_path)
    assert len(calls.calls) == SWEEP_KEPT_LIMIT + 1
    assert not manifest_path(manifest.run_id, tmp_path).exists()


def test_a_pr_that_opens_and_merges_between_sweeps_restarts_a_stopped_batch(tmp_path):
    manifest = _manifest(tmp_path, [B2])
    merged = {B2.branch: "https://github.com/o/r/pull/1"}
    tools, calls = fake_tools(
        answers={"daniel-server": ok(UNMERGED)}, merged_prs=merged
    )
    for _ in range(SWEEP_KEPT_LIMIT + 1):
        _sweep(tools, (), tmp_path)
    assert len(calls.calls) == SWEEP_KEPT_LIMIT
    merged[B2.branch] = "https://github.com/o/r/pull/2"
    calls.answers["daniel-server"] = ok("removed: /w2")
    _sweep(tools, (), tmp_path)
    assert len(calls.calls) == SWEEP_KEPT_LIMIT + 1
    assert not manifest_path(manifest.run_id, tmp_path).exists()


def test_a_unit_still_active_never_stops_the_sweep(tmp_path):
    _manifest(tmp_path, [B2])
    active = ok(f"kept: /w2 — unit fanout-2 {UNIT_ACTIVE}")
    tools, calls = fake_tools(answers={"daniel-server": active})
    for _ in range(SWEEP_KEPT_LIMIT + 2):
        _sweep(tools, (), tmp_path)
    assert len(calls.calls) == SWEEP_KEPT_LIMIT + 2


def _stopped_then_gone(tmp_path, state):
    """B2 stopped by the sweep, its tree since removed, and its issue in `state`."""
    manifest = _manifest(tmp_path, [B2])
    issues = [Issue(2, "t", state)]
    tools, calls = fake_tools(answers={"daniel-server": ok(UNMERGED)}, issues=issues)
    for _ in range(SWEEP_KEPT_LIMIT + 1):
        _sweep(tools, (), tmp_path)
    calls.answers["daniel-server"] = ok("gone\n")
    return manifest, tools


def test_a_stopped_batch_whose_tree_is_gone_and_issues_closed_is_retired(tmp_path):
    manifest, tools = _stopped_then_gone(tmp_path, IssueState.CLOSED)
    lines = _sweep(tools, (), tmp_path)
    assert not manifest_path(manifest.run_id, tmp_path).exists()
    assert lines[:1] == [
        "clean 20260101T000010Z: 2 on daniel-server: its tree /w2 is gone and its "
        "issues are closed, so the sweep records it removed; branch worktree-fanout-2 "
        "is left as it is"
    ]


def test_a_stopped_batch_whose_tree_is_gone_but_an_issue_is_open_is_kept(tmp_path):
    manifest, tools = _stopped_then_gone(tmp_path, IssueState.OPEN)
    _sweep(tools, (), tmp_path)
    assert manifest_path(manifest.run_id, tmp_path).exists()
