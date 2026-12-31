"""`remote_clean_command`'s shell chain, EXECUTED against a scratch repo.

An assertion on the chain's shape passes a quoting or ordering regression; these run it under
`bash -c`, so what the shell does decides the verdict. What `clean-one` itself does with a tree
is in test_fanout_clean_real_git.py.

Every test passes `remote_clean_command` its `repo` seam, pointing at a scratch checkout.
Aimed at the default instead, this chain
runs `fetch`, `branch -D` and `worktree remove` against /home/ubuntu/server — the checkout
every live session on this host shares — and the isolation guard cannot see it, because it
reads Bash tool command text and this is a pytest subprocess.

The chain's `systemctl --user reset-failed` goes to a recording stub on PATH rather than this
host's real user manager, which is what leakguard requires.
`test_an_active_unit_is_kept_and_nothing_is_touched` reads its record, so the stub cannot
silently stop being reached.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_clean_chain.py
"""

import shutil
from functools import partial

from dev.fanout_lib.clean import remote_clean_command
from dev.fanout_lib.record_store import STATE_SUBDIR, held_hook_root
from lib.git_testing import git, init_repo
from _chain_fakes import BRANCH, UNIT, add_origin, execute_chain, stubbed_bin


def _branches(repo):
    return git(repo, "branch", "--list").stdout


def _registrations(repo):
    return git(repo, "worktree", "list", "--porcelain").stdout


def _scratch_with_a_gone_worktree(tmp_path):
    """A locked batch registration with nothing behind it, on a branch that holds no commit.

    The `origin` is real because the chain's `git fetch --quiet origin master` is `&&`-joined
    to everything after it — without a remote it short-circuits and the test proves nothing.

    Returns:
        `(repo, worktree path)`.
    """
    repo = init_repo(tmp_path / "repo", initial_commit="init")
    add_origin(repo)
    worktree = tmp_path / "w"
    git(repo, "worktree", "add", "-q", "-b", BRANCH, str(worktree))
    git(repo, "worktree", "lock", "--reason", UNIT, str(worktree))
    shutil.rmtree(worktree)
    return repo, worktree


def _run_chain(repo, worktree, stub_bin):
    command = partial(remote_clean_command, repo=str(repo), server=str(repo))
    return execute_chain(command, repo, worktree, stub_bin)


def test_a_cleaned_batch_loses_the_hook_copy_a_killed_run_left(tmp_path, monkeypatch):
    repo, worktree = _scratch_with_a_gone_worktree(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    held = held_hook_root(tmp_path / "home" / STATE_SUBDIR, "x")
    held.mkdir(parents=True)
    proc = _run_chain(repo, worktree, stubbed_bin(tmp_path, ""))
    assert proc.stdout.strip() == f"removed: {worktree} (already gone)", proc.stderr
    assert not held.exists()


def test_a_failed_fetch_stops_the_chain_and_touches_nothing(tmp_path):
    """Without a fresh `origin`, the merged check could judge a stale tip, so nothing runs."""
    repo, worktree = _scratch_with_a_gone_worktree(tmp_path)
    git(repo, "remote", "set-url", "origin", str(tmp_path / "no-such-origin.git"))
    proc = _run_chain(repo, worktree, stubbed_bin(tmp_path, ""))
    assert proc.stdout.strip() == ""
    assert BRANCH in _branches(repo)
    assert str(worktree) in _registrations(repo)


def test_an_active_unit_is_kept_and_nothing_is_touched(tmp_path):
    """FLAGGED half: a batch still running is never cleaned out from under itself.

    The branch holds no commit, so only the refusal keeps it: a clean tree at master is
    exactly what a running batch that has not committed yet looks like, and the merge check
    reads it as landed.
    """
    repo, worktree = _scratch_with_a_gone_worktree(tmp_path)
    stub_bin = stubbed_bin(tmp_path, "", unit_active=True)
    proc = _run_chain(repo, worktree, stub_bin)
    assert proc.stdout.strip() == (
        f"kept: {worktree} — unit {UNIT} still active; stop it first"
    )
    assert BRANCH in _branches(repo)
    assert str(worktree) in _registrations(repo)
    # Nothing past the probe ran: no reset, no fetch, no gh.
    assert (stub_bin / "systemctl-calls").read_text().splitlines() == [
        f"--user is-active --quiet {UNIT}"
    ]
