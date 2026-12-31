"""`clean_one` against real git — a scratch repo and a real worktree, no `dirty` override.

Its siblings in test_fanout_clean.py drive `clean_one` through its seams, which cannot see what
`is_dirty` really raises on a tree git refuses to read. These build the tree and let the real
`lib.worktrees.is_dirty` and `remove` run against it.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_clean_real_git.py
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from dev.fanout_lib.clean import clean_one, delete_branch
from lib.git_testing import commit, git, git_out, init_repo, scrub_process_git_env
from lib.worktree_testing import ignore_foreign_slice_holds
from lib.repo_paths import REPO as REPO_ROOT
from lib.worktrees import Worktree, parse_worktree_list


def _repo_with_worktree(tmp_path: Path, monkeypatch, branch: str) -> tuple[Path, Path]:
    """A scratch repo and a worktree of it on `branch`.

    `remove()` and `clean_one`'s own `git branch -D` call take no environment argument, so
    the scrub covers this whole process: under a git hook they would inherit `GIT_DIR`, which
    `-C <scratch repo>` does not override.
    """
    scrub_process_git_env(monkeypatch)
    repo = init_repo(tmp_path / "repo", initial_commit="init")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    return repo, wt


def _registered(repo: Path) -> list[Worktree]:
    return parse_worktree_list(git(repo, "worktree", "list", "--porcelain").stdout)


def _clean(repo: Path, wt: Path, merged: bool = True) -> tuple[str, str]:
    """`clean_one` on `wt` with the merge check answered and every other seam real."""
    tree = next(t for t in _registered(repo) if t.path == str(wt))
    return clean_one(str(repo), tree, ask=lambda *a, **k: merged)


def _branches(repo: Path) -> str:
    return git(repo, "branch", "--list").stdout


@pytest.mark.parametrize("stub", [False, True], ids=["no-directory", "leftover"])
@pytest.mark.parametrize(
    ("merged", "verdict"),
    [
        (True, ("removed", "(already gone)")),
        (False, ("kept", "— branch gone-branch unmerged, tree gone")),
    ],
    ids=["landed", "unmerged"],
)
def test_a_gone_tree_is_deregistered_and_only_a_landed_branch_goes(
    tmp_path, monkeypatch, stub, merged, verdict
):
    """A leftover directory has no `.git` file, so `git status` there would read around it."""
    ignore_foreign_slice_holds(monkeypatch)
    repo, wt = _repo_with_worktree(tmp_path, monkeypatch, "gone-branch")
    git(repo, "worktree", "lock", "--reason", "fanout-x", str(wt))
    shutil.rmtree(wt)
    if stub:
        (wt / ".remember").mkdir(parents=True)

    assert _clean(repo, wt, merged) == verdict
    assert not wt.exists()
    assert str(wt) not in [t.path for t in _registered(repo)]
    assert ("gone-branch" in _branches(repo)) is not merged


def test_a_leftover_a_live_process_still_uses_is_kept_with_its_branch(
    tmp_path, monkeypatch
):
    ignore_foreign_slice_holds(monkeypatch)
    repo, wt = _repo_with_worktree(tmp_path, monkeypatch, "held-branch")
    (wt / ".git").unlink()
    holder = subprocess.Popen(["sleep", "60"], cwd=wt)
    try:
        got = _clean(repo, wt)
    finally:
        holder.kill()
        holder.wait()

    assert got == ("kept", f"— pid {holder.pid} still uses it")
    assert wt.is_dir()
    assert "held-branch" in _branches(repo)


def _with_origin(tmp_path, repo: Path) -> None:
    origin = init_repo(tmp_path / "origin.git", bare=True)
    git(repo, "remote", "add", "origin", str(origin))


def test_a_present_merged_worktree_drops_its_origin_branch_too(tmp_path, monkeypatch):
    """The ruleset blocks GitHub's delete-on-merge, so `clean_one` removes origin's copy."""
    ignore_foreign_slice_holds(monkeypatch)
    repo, wt = _repo_with_worktree(tmp_path, monkeypatch, "done-branch")
    _with_origin(tmp_path, repo)
    git(repo, "push", "-q", "origin", "done-branch")

    assert _clean(repo, wt) == ("removed", "")
    assert git(repo, "ls-remote", "--heads", "origin", "done-branch").stdout == ""


def _origin_ahead_of_its_branch(tmp_path: Path, monkeypatch) -> Path:
    """A repo whose origin holds a commit on `done-branch` that the local branch lacks."""
    scrub_process_git_env(monkeypatch)
    repo = init_repo(tmp_path / "repo", initial_commit="init")
    _with_origin(tmp_path, repo)
    git(repo, "branch", "done-branch")
    commit(repo, "unlanded", **{"a.txt": "a\n"})
    git(repo, "push", "-q", "origin", "master:refs/heads/done-branch")
    return repo


def test_an_origin_copy_that_has_not_landed_keeps_both_branches(tmp_path, monkeypatch):
    repo = _origin_ahead_of_its_branch(tmp_path, monkeypatch)

    ok, why = delete_branch(str(repo), "done-branch", landed=lambda *a: False)

    assert not ok and "has not landed" in why
    assert "done-branch" in git(repo, "ls-remote", "--heads", "origin").stdout
    assert "done-branch" in _branches(repo)


def test_a_push_that_lands_after_the_tip_was_judged_keeps_origins_branch(
    tmp_path, monkeypatch
):
    repo = _origin_ahead_of_its_branch(tmp_path, monkeypatch)

    def landed_then_pushed(*_: str) -> bool:
        commit(repo, "later", **{"a.txt": "b\n"})
        git(repo, "push", "-q", "origin", "master:refs/heads/done-branch")
        return True

    ok, why = delete_branch(str(repo), "done-branch", landed=landed_then_pushed)

    assert not ok and why.startswith("origin copy: ")
    later = git_out(repo, "rev-parse", "master")
    assert later in git(repo, "ls-remote", "--heads", "origin", "done-branch").stdout
    assert "done-branch" in _branches(repo)


def test_a_worktree_whose_submodule_gitdir_dangles_is_kept_and_names_the_git_error(
    tmp_path, monkeypatch
):
    """`git status` fatals in a worktree whose submodule `.git` file points nowhere.

    The real `is_dirty`, because a fake raising on cue would still pass if `git_dirty` were
    given `check=False`.
    """
    upstream = init_repo(tmp_path / "sub-upstream", initial_commit="init")
    repo, wt = _repo_with_worktree(tmp_path, monkeypatch, "broken-sub")
    git(
        wt,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(upstream),
        "sub",
    )
    git(wt, "commit", "-q", "-m", "add sub", "--no-gpg-sign")
    (wt / "sub" / ".git").write_text("gitdir: ../../nowhere/modules/sub\n")
    # The scenario this test exists to cover: git itself cannot read the tree.
    with pytest.raises(subprocess.CalledProcessError):
        git(wt, "status", "--porcelain")

    state, why = _clean(repo, wt)

    assert state == "kept"
    # git 2.56 reworded the dangling-gitfile fatal; accept either version's text.
    assert "git status failed" in why
    assert (
        "not a git repository" in why
        or "gitfile does not point to a valid repository" in why
    ), why
    # Unreadable is not clean: the tree and its branch both survive.
    assert wt.exists()
    assert "broken-sub" in _branches(repo)


def _merged_tree_under_the_repo_gitignore(
    tmp_path: Path, monkeypatch
) -> tuple[Path, Path]:
    """A worktree with a scratch draft in it, on a commit of THIS repo's `.gitignore`.

    The real file, not a hand-written ignore line: a copy would pass with the rule deleted.
    `add -f`, because the file's own `/*` deny ignores `.gitignore` while it is untracked.
    """
    repo, wt = _repo_with_worktree(tmp_path, monkeypatch, "drafted-branch")
    (wt / ".gitignore").write_text((REPO_ROOT / ".gitignore").read_text())
    (wt / "README.md").write_text("x\n")
    git(wt, "add", "-f", ".gitignore", "README.md")
    git(wt, "commit", "-q", "-m", "gitignore", "--no-gpg-sign")
    (wt / ".claude" / "scratch").mkdir(parents=True)
    (wt / ".claude" / "scratch" / "pr-4428.md").write_text("PR body draft\n")
    return repo, wt


def test_a_merged_tree_holding_only_a_scratch_draft_is_removed(tmp_path, monkeypatch):
    """A kept tree holds one of its host's batch slots."""
    ignore_foreign_slice_holds(monkeypatch)
    repo, wt = _merged_tree_under_the_repo_gitignore(tmp_path, monkeypatch)

    assert _clean(repo, wt) == ("removed", "")
    assert not wt.exists()
    assert "drafted-branch" not in _branches(repo)


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(".claude/notes.md", id="untracked-outside-scratch"),
        pytest.param("README.md", id="modified-tracked"),
    ],
)
def test_a_merged_tree_with_other_changes_beside_a_scratch_draft_is_kept(
    tmp_path, monkeypatch, extra
):
    repo, wt = _merged_tree_under_the_repo_gitignore(tmp_path, monkeypatch)
    (wt / extra).write_text("unlanded work\n")

    state, why = _clean(repo, wt)

    assert state == "kept" and "uncommitted" in why
    assert (wt / extra).exists()
    assert "drafted-branch" in _branches(repo)
