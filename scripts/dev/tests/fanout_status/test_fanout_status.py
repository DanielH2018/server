"""status parses one ssh call per host into per-batch verdicts — spec §4-5.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status.py
"""

import dataclasses
import subprocess

import pytest

from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.status import (
    STUCK_STEP,
    parse_status,
    status_line,
)
from dev.fanout_lib.place import main
from _fanout_fakes import HEADROOM, HOST_KEY, fake_tools, labelled_issue, ok

B = Batch(
    "b",
    "daniel-box",
    "/home/ubuntu/server/.claude/worktrees/fanout-b",
    "worktree-fanout-b",
    "fanout-b",
    [1],
    "t",
)

EXITED_0 = "=== b\nActiveState=inactive\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
RUNNING = "=== b\nActiveState=active\nResult=success\nExecMainStatus=0\n--- stderr\n--- report\n"
LANDED = "--- verdict\nVERDICT: settled\n"
DONE = (
    EXITED_0
    + '{"type":"result","result":"Opened https://github.com/DanielH2018/server/pull/1500 for #1."}\n'
    + LANDED
)
# The same batch, stopped the moment `gh pr create` returned: a PR and no verdict anywhere.
OPENED_BUT_NOT_LANDED = (
    EXITED_0
    + '{"type":"result","result":"Opened https://github.com/DanielH2018/server/pull/1500 for #1."}\n'
)
FAILED = "=== b\nActiveState=failed\nResult=exit-code\nExecMainStatus=1\n--- stderr\nError: not logged in\n--- report\n"
VANISHED = "=== b\nActiveState=inactive\nResult=success\nExecMainStatus=\n--- stderr\n--- report\n"
# The agent removed its own worktree on exit, so the unit exited 0 with no report.json to read.
FINISHED_AND_TIDIED = (
    "=== b\nActiveState=inactive\nResult=success\nExecMainStatus=0\n"
    "--- stderr\n\n--- report\n"
)
DONE_WITH_STRAY_MARKER_IN_STDERR = (
    "=== b\nActiveState=inactive\nResult=success\nExecMainStatus=0\n"
    "--- stderr\n=== 12 boom\n--- report\n"
    '{"type":"result","result":"Opened https://github.com/o/r/pull/9"}\n' + LANDED
)
# The same shape as DONE — the unit exited 0 and systemd calls it a success — but the
# session itself reports failure, the way renovate_agent's agent_logic reads that stream.
DONE_SHAPED_BUT_ERRORED = (
    EXITED_0 + '{"type":"result","result":"gave up part way","is_error":true,'
    '"terminal_reason":"max turns reached",'
    '"permission_denials":[{"tool_name":"Bash"},{"tool_name":"Write"}]}\n'
)

STOPPED_ON_A_PROGRESS_REPORT = (
    EXITED_0 + '{"type":"result","result":"Tests pass. Next I will open the PR."}\n'
)
STOPPED_ON_A_BLOCKER = (
    EXITED_0
    + '{"type":"result","result":"Fixed the parser.\\nneeds input: which host owns the apply?"}\n'
)
# Timed out: systemd stopped the unit and the killed process wrote no report; exit status can still
# read 0.
TIMED_OUT = (
    "=== b\nActiveState=failed\nResult=timeout\nExecMainStatus=0\n"
    "--- stderr\n\n--- report\n"
)
# The kernel killed the batch at its unit's MemoryMax; systemd records the kill as the Result.
OOM_KILLED = (
    "=== b\nActiveState=failed\nResult=oom-kill\nExecMainStatus=9\n"
    "--- stderr\n\n--- report\n"
)


def _launch(tools, tmp_path, *extra):
    root = ["--manifest-root", str(tmp_path)]
    return main(["launch", "--batch", "1", *root, *extra], tools)


def _status(tools, tmp_path, *batches):
    """The exit code of `place status --all` over one run of `batches`."""
    save(Manifest("20260101T000000Z", "o", list(batches)), root=tmp_path)
    root = ["--manifest-root", str(tmp_path)]
    return main(["status", "20260101T000000Z", "--all", *root], tools)


def _brief(run) -> str:
    briefs = [c[2] for c in run.host_calls if "cat > " in c[1]]
    assert len(briefs) == 1
    return briefs[0]


def test_running_done_and_failed_are_told_apart():
    assert parse_status([B], RUNNING)[0].state == "running"
    done = parse_status([B], DONE)[0]
    assert (
        done.state == "done"
        and done.pr_url == "https://github.com/DanielH2018/server/pull/1500"
    )
    failed = parse_status([B], FAILED)[0]
    assert (
        failed.state == "failed"
        and failed.exit_code == 1
        and "not logged in" in failed.stderr_tail
    )


def test_a_vanished_unit_with_no_report_is_not_failed_either():
    assert parse_status([B], VANISHED)[0].state == "no-report"


def test_a_batch_with_no_block_in_the_reply_stays_failed():
    assert parse_status([B], "=== other\nActiveState=inactive\n")[0].state == "failed"


def test_a_stray_marker_line_inside_stderr_does_not_split_the_block():
    done = parse_status([B], DONE_WITH_STRAY_MARKER_IN_STDERR)[0]
    assert done.state == "done"
    assert "=== 12 boom" in done.stderr_tail


def test_a_done_shaped_block_whose_result_reports_an_error_is_failed():
    errored = parse_status([B], DONE_SHAPED_BUT_ERRORED)[0]
    assert errored.state == "failed" and errored.is_error
    assert errored.terminal_reason == "max turns reached"
    assert errored.permission_denials == 2
    clean = parse_status([B], DONE)[0]
    assert clean.state == "done" and not clean.is_error
    assert clean.permission_denials == 0 and clean.terminal_reason == ""


def test_a_final_text_without_a_pr_url_is_not_done():
    """The flagged half; DONE above is the clean half with the same unit properties."""
    stopped = parse_status([B], STOPPED_ON_A_PROGRESS_REPORT)[0]
    assert stopped.state == "no-pr" and stopped.pr_url == ""
    assert parse_status([B], DONE)[0].state == "done"


def test_a_final_text_naming_a_blocker_line_reads_needs_input():
    assert parse_status([B], STOPPED_ON_A_BLOCKER)[0].state == "needs-input"


def test_a_unit_stopped_by_its_runtime_cap_is_failed_not_tidied_up():
    assert parse_status([B], TIMED_OUT)[0].state == "failed"
    assert parse_status([B], FINISHED_AND_TIDIED)[0].state == "no-report"


def test_an_oom_killed_batch_names_the_kill_on_its_failed_line():
    st = parse_status([B], OOM_KILLED)[0]
    line, tier = status_line(st, "daniel-box", B.branch, str)
    assert st.state == "failed" and tier == 5
    assert "(exit 9) result=oom-kill" in line


def test_cli_launch_reports_no_headroom_when_the_host_is_uncapped(tmp_path):
    tools, run = fake_tools(
        answers={"daniel-box": ok(f"1\nmax\n1\nmax\n0\n33554432\n{HOST_KEY}\n")},
        issues=[labelled_issue(1, "t")],
    )
    assert _launch(tools, tmp_path) == 3
    # NoHeadroom stops before any launch call.
    assert not any("worktree add" in c[1] for c in run.host_calls)


def test_a_failed_and_a_successful_health_read_both_surface_in_the_brief(tmp_path):
    # Each half is its own run with its own manifest root: `launch` refuses a batch id live in any
    # run under its root.
    tools, run = fake_tools(
        answers={"daniel-box": ok(HEADROOM)},
        issues=[labelled_issue(1, "t")],
    )
    run.answers_by_call = [
        ok(HEADROOM),
        subprocess.CompletedProcess(["x"], 1, stdout="", stderr="not logged in"),
    ]
    assert _launch(tools, tmp_path, "--host", "daniel-box") == 0
    assert (
        "[daniel-box] session-health read failed (exit 1) — banner state unknown"
        in _brief(run)
    )

    tools, run = fake_tools(
        answers={"daniel-server": ok(HEADROOM)},
        issues=[labelled_issue(1, "t", body="k8s/roles/sonarr/tasks/main.yml")],
    )
    run.answers_by_call = [ok(HEADROOM), ok("sonarr line one\nsonarr line two\n")]
    assert _launch(tools, tmp_path / "second-run", "--host", "daniel-server") == 0
    brief = _brief(run)
    assert "[daniel-server] sonarr line one" in brief
    assert "[daniel-server] sonarr line two" in brief


def test_a_health_read_timeout_surfaces_in_the_brief(tmp_path):
    tools, run = fake_tools(
        answers={"daniel-box": ok(HEADROOM)},
        issues=[labelled_issue(1, "t")],
    )
    run.answers_by_call = [
        ok(HEADROOM),
        subprocess.TimeoutExpired(cmd="ssh", timeout=40.0),
    ]
    assert _launch(tools, tmp_path, "--host", "daniel-box") == 0
    assert "session-health read failed (timed out)" in _brief(run)


def test_cli_status_reads_a_refused_ssh_as_unread(tmp_path, capsys):
    tools, fake_run = fake_tools()
    fake_run.answers_by_call = [
        subprocess.CompletedProcess([], 255, "", "ssh: connect: Connection refused")
    ]
    assert _status(tools, tmp_path, B) == 75
    out = capsys.readouterr().out
    assert "b on daniel-box: host not read" in out and "failed" not in out


def test_cli_status_reads_a_host_whose_command_exits_1(tmp_path, capsys):
    """The status command's last `grep` exits 1 on a healthy host with no landing logs."""
    tools, fake_run = fake_tools()
    fake_run.answers_by_call = [subprocess.CompletedProcess([], 1, FAILED, "")]
    assert _status(tools, tmp_path, B) == 5
    assert "b on daniel-box: failed" in capsys.readouterr().out


def test_cli_status_ranks_a_failed_batch_over_another_hosts_read_timeout(
    tmp_path, capsys
):
    # 75 is numerically larger than 5, so a `max` over the tiers would misreport a failed batch.
    timed_out = Batch(
        "2", "daniel-server", "/w/2", "worktree-fanout-2", "fanout-2", [2], "t"
    )
    tools, fake_run = fake_tools()
    fake_run.answers_by_call = [
        ok(FAILED),
        subprocess.TimeoutExpired(cmd="ssh", timeout=30.0),
    ]
    code = _status(tools, tmp_path, B, timed_out)
    out = capsys.readouterr().out
    assert "2 on daniel-server: host not read" in out
    assert "b on daniel-box: failed" in out
    assert code == 5


def test_cli_status_keeps_a_tidied_up_batch_unresolved_when_no_pr_merged(
    tmp_path, capsys
):
    tools, _ = fake_tools(answers={"daniel-box": ok(FINISHED_AND_TIDIED)})
    code = _status(tools, tmp_path, B)
    assert code == 1
    out = capsys.readouterr().out
    assert "b on daniel-box: no-report" in out
    assert f"no merged PR for {B.branch}" in out


def test_cli_status_still_exits_5_for_a_batch_that_crashed(tmp_path, capsys):
    tools, _ = fake_tools(
        answers={"daniel-box": ok(FAILED)},
        merged_prs={B.branch: "https://github.com/o/r/pull/1699"},
    )
    code = _status(tools, tmp_path, B)
    assert code == 5
    assert "b on daniel-box: failed (exit 1)" in capsys.readouterr().out


def test_cli_status_reports_a_cleaned_batch_without_reading_the_host(tmp_path, capsys):
    """F6: `clean` resets the unit and deletes report.json, which parse_status reads as failed."""
    cleaned = dataclasses.replace(B, removed_at="2026-09-10T12:00:00+00:00")
    tools, calls = fake_tools()
    code = _status(tools, tmp_path, cleaned)
    assert code == 0
    assert not calls.calls
    assert (
        "b on daniel-box: cleaned (2026-09-10T12:00:00+00:00)"
        in capsys.readouterr().out
    )


def test_a_landing_host_batch_with_a_pr_and_no_verdict_is_not_done():
    """The flagged half; DONE is the clean half with the same unit properties."""
    stopped = parse_status([B], OPENED_BUT_NOT_LANDED)[0]
    assert stopped.state == "no-verdict"
    assert stopped.pr_url == "https://github.com/DanielH2018/server/pull/1500"
    line, tier = status_line(stopped, "daniel-box", B.branch, str)
    assert tier == 1
    assert stopped.pr_url in line and "land.sh printed no VERDICT" in line
    assert parse_status([B], DONE)[0].state == "done"


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        (STOPPED_ON_A_PROGRESS_REPORT, "no-pr"),
        (FINISHED_AND_TIDIED, "no-report"),
        (OPENED_BUT_NOT_LANDED, "no-verdict"),
        (OOM_KILLED, "failed"),
    ],
)
def test_a_stuck_batchs_line_ends_with_its_next_step(reply, state):
    stuck = parse_status([B], reply)[0]
    line, _ = status_line(stuck, "daniel-box", B.branch, str)
    assert stuck.state == state
    assert line.endswith(f"; next: {STUCK_STEP[stuck.state]}")


def test_the_agents_own_verdict_line_finishes_a_batch_whose_land_log_was_unreadable():
    echoed = OPENED_BUT_NOT_LANDED.replace('for #1."}', 'for #1.\\nVERDICT: settled"}')
    assert parse_status([B], echoed)[0].state == "done"


def test_a_batch_that_stops_at_its_pr_is_done_on_the_pr_url_alone():
    """A daniel-server batch and another repo's owe no verdict."""
    for own in ({"host": "daniel-server"}, {"repo": "DanielH2018/dotfiles"}):
        stopped = dataclasses.replace(B, **own)
        assert parse_status([stopped], OPENED_BUT_NOT_LANDED)[0].state == "done", own


def test_another_repos_batch_does_not_land_on_this_repos_merged_pr(tmp_path, capsys):
    """Both repos name a batch branch `worktree-fanout-<n>`."""
    tools, _ = fake_tools(answers={"daniel-box": ok(FINISHED_AND_TIDIED)})
    pr = "https://github.com/DanielH2018/server/pull/1699"
    tools = dataclasses.replace(
        tools, merged_pr=lambda _branch, repo: pr if repo == B.repo else ""
    )
    dotfiles = dataclasses.replace(B, repo="DanielH2018/dotfiles")
    assert _status(tools, tmp_path, dotfiles) == 1
    assert "b on daniel-box: no-report" in capsys.readouterr().out
