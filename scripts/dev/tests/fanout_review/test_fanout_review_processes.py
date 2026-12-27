"""The review pipeline's process boundary, and the reap that ends a test run it starts.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_processes.py
"""

import os
import subprocess

import pytest

from dev.fanout_lib.review.processes import reaping, run_process
from dev.fanout_lib.review.review_ci import pr_head
from lib import gh_rate_limit, proc_testing

SECONDARY = "gh: You have exceeded a secondary rate limit. (HTTP 403)"
HEAD = "4f83e234d0000000000000000000000000000000"


def _answering(*answers):
    """A `subprocess.run` answering `(returncode, stdout, stderr)` in turn, and its calls."""
    queue, calls = list(answers), []

    def run(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        code, out, err = queue.pop(0)
        return subprocess.CompletedProcess(argv, code, out, err)

    return run, calls


def test_a_rate_limited_head_read_is_waited_out_rather_than_read_as_no_head():
    run, _ = _answering((1, "", SECONDARY), (0, f'{{"headRefOid": "{HEAD}"}}', ""))
    slept: list[float] = []

    def runner(argv, stdin):
        return run_process(argv, stdin, run=run, sleep=slept.append)

    assert pr_head(runner, "12", "o/n") == HEAD
    assert slept == [gh_rate_limit.SECONDARY_WAIT_S]


def test_a_command_that_is_not_gh_runs_once_whatever_it_prints():
    run, calls = _answering((1, "", SECONDARY))
    slept: list[float] = []
    proc = run_process(["claude", "-p"], "brief", run=run, sleep=slept.append)
    assert (proc.returncode, calls, slept) == (1, [(["claude", "-p"], "brief")], [])


def test_a_gh_call_goes_through_lib_gh_which_counts_it():
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs, argv=argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    argv = ["gh", "pr", "comment", "12", "--body-file", "-"]
    run_process(argv, "the review", run=run)
    assert (seen["argv"], seen["input"]) == (argv, "the review")
    # Only `lib.gh.gh` sets this, and it counts the call in the session's quota ledger.
    assert seen["env"]["GH_PROMPT_DISABLED"] == "1"


def test_a_process_a_test_run_leaves_behind_is_killed_when_the_block_ends():
    """One the implementer's test started could edit the worktree after the review read it."""
    orphan = ["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"]
    with reaping():
        pid = int(proc_testing.run(orphan, check=True).stdout)
        os.kill(pid, 0)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
