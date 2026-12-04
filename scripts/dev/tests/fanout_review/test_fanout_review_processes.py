"""The review pipeline's process boundary waits out a `gh` rate limit before a phase reads it.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_processes.py
"""

import json
import subprocess

import gh_quota
from dev.fanout_lib.review.processes import run_process
from dev.fanout_lib.review.review_ci import pr_head
from lib import gh_rate_limit

# 2100-01-01, so the quota window in the ledger test stays open under the real clock.
WINDOW_END = 4_102_444_800

SECONDARY = "gh: You have exceeded a secondary rate limit. (HTTP 403)"
HEAD = "4f83e234d0000000000000000000000000000000"


def _answering(*answers, envs=None):
    """A `subprocess.run` answering `(returncode, stdout, stderr)` in turn, and its calls."""
    queue, calls = list(answers), []

    def run(argv, **kwargs):
        calls.append((argv, kwargs.get("input")))
        if envs is not None:
            envs.append(kwargs.get("env") or {})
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


def test_a_gh_call_is_counted_in_the_ledger_and_never_prompts(monkeypatch, tmp_path):
    monkeypatch.setenv("GH_QUOTA_MODE", "record")
    monkeypatch.setenv("GH_QUOTA_DIR", str(tmp_path))
    monkeypatch.setenv("GH_TOKEN", "not-a-real-token")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "review-under-test")
    resources = {
        "graphql": {"used": 40, "limit": 5000, "reset": WINDOW_END},
        "core": {"used": 0, "limit": 5000, "reset": WINDOW_END},
    }

    def sample(argv, **_kwargs):
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"resources": resources}), ""
        )

    # Reading the ledger first takes the sample here, so the call below does not run one.
    ledger = gh_quota.Ledger(root=tmp_path, run=sample)
    ledger.windows()
    envs: list[dict] = []
    run, calls = _answering((0, "", ""), envs=envs)
    argv = ["gh", "pr", "comment", "12", "--body-file", "-"]
    run_process(argv, "the review", run=run, sleep=lambda _: None)
    (window,) = ledger.windows()
    assert window.sessions == {"review-under-test": {"pr comment": 1}}
    assert calls == [(argv, "the review")]
    assert envs[0]["GH_PROMPT_DISABLED"] == "1"
