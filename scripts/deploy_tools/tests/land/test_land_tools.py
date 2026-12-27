"""The real boundary implementations build the right process, in the right checkout.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_tools.py
"""

import os
import signal
from functools import partial
from pathlib import Path

import pytest
from ci_verdict import CheckRun
from deploy_tools import await_ci
from deploy_tools.land_lib import tools
from lib.git_testing import commit, init_repo, scrubbed_env
from lib.proc_testing import run


def test_syslog_sends_the_line_itself_at_notice_under_the_boards_tag(syslog_received):
    tools.syslog("event=landing pr=1")
    assert (
        syslog_received()
        == f"<13>landing-annotation[{os.getpid()}]: event=landing pr=1"
    )


def _snapshot_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """A two-commit repo inside tmp_path, its first commit and its second."""
    repo = init_repo(tmp_path / "repo")
    return repo, commit(repo, "one", one="one"), commit(repo, "two", two="two")


def test_the_gate_snapshot_is_a_worktree_of_the_named_commit(tmp_path):
    """CLEAN half: the gate renders the commit that was deployed, not the checkout's HEAD."""
    repo, first, second = _snapshot_repo(tmp_path)
    with tools.gate_snapshot(repo, first) as snap:
        assert snap is not None
        head = run(
            ["git", "rev-parse", "HEAD"],
            cwd=snap,
            env=scrubbed_env(),
            check=True,
        ).stdout.strip()
        assert head == first and head != second
        assert os.environ[tools.UV_PROJECT_ENVIRONMENT] == str(repo / ".venv")
        assert (snap / "one").exists()
    assert not snap.exists()
    assert tools.UV_PROJECT_ENVIRONMENT not in os.environ
    # And it deregistered itself, or the next `git worktree add` in this repo trips over it.
    listed = run(
        ["git", "worktree", "list"],
        cwd=repo,
        env=scrubbed_env(),
        check=True,
    ).stdout
    assert str(snap) not in listed


def test_a_snapshot_of_an_unresolvable_commit_is_none(tmp_path):
    """REJECTING half: it answers None rather than raising; the CALLER decides what that means.

    `health_verdict.gate_from_the_deployed_tree` is where None is turned into a verdict, and
    None must not read as permission to gate the primary.
    """
    repo, _first, _second = _snapshot_repo(tmp_path)
    with tools.gate_snapshot(repo, "deadbeefdeadbeefdeadbeef") as snap:
        assert snap is None
    assert tools.UV_PROJECT_ENVIRONMENT not in os.environ


def test_a_sigterm_during_the_gate_still_removes_the_worktree(tmp_path):
    """A default SIGTERM skips every `finally` and leaves a registered worktree behind.

    The handler is installed for the life of the snapshot and restored after it, so the signal
    arrives as a KeyboardInterrupt the `finally` can run under -- and pytest's own handlers are
    the ones in place again afterwards.
    """
    repo, first, _second = _snapshot_repo(tmp_path)
    before = signal.getsignal(signal.SIGTERM)
    kept: list[Path] = []

    def snapshot_then_sigterm() -> None:
        with tools.gate_snapshot(repo, first) as snap:
            assert snap is not None
            kept.append(snap)
            os.kill(os.getpid(), signal.SIGTERM)

    with pytest.raises(KeyboardInterrupt):
        snapshot_then_sigterm()
    assert not kept[0].exists()
    assert signal.getsignal(signal.SIGTERM) is before
    listed = run(
        ["git", "worktree", "list"],
        cwd=repo,
        env=scrubbed_env(),
        check=True,
    ).stdout
    assert str(kept[0]) not in listed


def test_the_gate_snapshot_defaults_to_the_landing_cache_on_disk_not_tmp(
    tmp_path, monkeypatch
):
    repo, first, _second = _snapshot_repo(tmp_path)
    monkeypatch.delenv(tools.GATE_TMP_ROOT_ENV)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    with tools.gate_snapshot(repo, first) as snap:
        assert snap is not None
        assert (
            snap.parent.parent == tmp_path / "home" / ".cache" / "homelab" / "land-gate"
        )


def _wait_args(timeout_s, token):
    """The (interval, walk_descendants) `await_ci_verdict` hands `await_ci.wait`."""
    seen = []

    def wait(sha, budget, interval, walk_descendants, on_runs):
        seen.append((interval, walk_descendants))
        return 0, f"{sha[:8]}: CI green"

    tools.await_ci_verdict(
        "abc123def", timeout_s, lambda done, total: None, wait=wait, token=lambda: token
    )
    return seen


def test_a_ci_read_counts_its_check_runs_finished_of_those_listed():
    runs = [
        *(
            CheckRun(name, "completed", "success")
            for name in await_ci.REQUIRED_CONTEXTS
        ),
        CheckRun("an optional check", "in_progress", None),
    ]
    wait = partial(await_ci.wait, fetch=lambda sha: runs, fetch_suites=lambda sha: [])
    counts = []
    verdict = tools.await_ci_verdict(
        "abc123def",
        0,
        lambda *count: counts.append(count),
        wait=wait,
        token=lambda: "t",
    )
    assert verdict.rc == 0
    assert counts == [(len(runs) - 1, len(runs))]


def test_an_anonymous_ci_wait_backs_off_and_walks_no_descendants(capsys):
    """Anonymous reads get 60/hour per IP, shared by every anonymous reader there."""
    (interval, walk) = _wait_args(1200, None)[0]
    assert interval >= 60
    assert walk is False
    assert "gh auth login" in capsys.readouterr().err


def test_an_authenticated_ci_wait_keeps_the_20s_poll_and_the_walk(capsys):
    assert _wait_args(1200, "ghp_token") == [(20, True)]
    assert capsys.readouterr().err == ""
