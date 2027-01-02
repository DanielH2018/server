"""`clean` converges across passes, and a cleaned batch stays cleaned — Ruling 30.

Split from test_fanout_clean.py. The behaviour
under test is a two-pass sequence, so these drive `main` over a saved manifest rather than
`clean_one` directly.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_clean_convergence.py
"""

import dataclasses
import json
import subprocess

from dev.fanout_lib.clean import (
    SWEEP_BUDGET_S,
    UNIT_ACTIVE,
    read_clean_result,
    sweep_runs,
)
from dev.fanout_lib.manifest import (
    SWEEP_KEPT_LIMIT,
    Batch,
    Manifest,
    add,
    all_runs,
    load,
    path as manifest_path,
    record,
    retired_path,
    save,
)
from dev.fanout_lib.place import main
from _fanout_fakes import fake_tools, ok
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


def test_a_sweep_keeps_what_another_command_saved_while_a_leg_ran(tmp_path):
    manifest = _manifest(tmp_path, [B1, B2])
    tools, calls = fake_tools(
        answers={"daniel-box": ok("kept: /w1 not merged"), "daniel-server": ok("")}
    )

    def run(host, command, timeout, stdin=None):
        if host == "daniel-box":
            other = load(manifest.run_id, tmp_path)
            resumed = other.batches[1].resumed_for_conflict()
            record(other, other.batches[1], resumed, tmp_path)
            gone = dataclasses.replace(resumed, removed_at="abandoned")
            record(other, resumed, gone, tmp_path)
        return calls(host, command, timeout, stdin)

    sweep_runs(
        dataclasses.replace(tools, run=run), frozenset(), lambda _: None, tmp_path
    )
    first, second = load(manifest.run_id, tmp_path).batches
    assert first.sweep_kept.passes == 1
    assert (second.removed_at, second.conflict_resumes) == ("abandoned", 1)


def test_a_batch_added_after_an_earlier_one_was_removed_is_live_again(tmp_path):
    """A launch adds its batches one at a time, and a clean can finish one in between."""
    run = Manifest("20260101T000010Z", "o", [])
    add(run, B1, tmp_path)
    cleaned = load(run.run_id, tmp_path)
    gone = dataclasses.replace(B1, removed_at="t")
    record(cleaned, B1, gone, tmp_path)
    assert not manifest_path(run.run_id, tmp_path).exists()
    add(run, B2, tmp_path)
    assert [b.to_json() for b in all_runs(tmp_path)[0].batches] == [
        gone.to_json(),
        B2.to_json(),
    ]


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


def test_a_batch_launched_while_the_sweep_reads_a_host_stays_in_the_manifest(tmp_path):
    active = ok(f"kept: /w/2 — unit fanout-2 {UNIT_ACTIVE}")
    manifest = _manifest(tmp_path, [B2])
    tools, _calls = fake_tools(answers={"daniel-server": active})

    def launch_meanwhile(host, command, timeout, stdin):
        save(Manifest(manifest.run_id, "o", [B2, B1]), root=tmp_path)
        return active

    tools = dataclasses.replace(tools, run=launch_meanwhile)
    _sweep(tools, (), tmp_path)
    left = json.loads(manifest_path(manifest.run_id, tmp_path).read_text())
    assert [b["batch"] for b in left["batches"]] == ["2", "1"]
