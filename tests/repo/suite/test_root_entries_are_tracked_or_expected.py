"""Every entry at the repo root is tracked by git or in the set the root ignore expects.

`.gitignore` opens with `/*` and allow-lists each tracked root entry by name, so a new root-level
file is invisible to `git status` and never reaches a commit. A tool's output directory left
untracked at the root parks `homelab-checkout-sync` (repo CLAUDE.md, *Pre-commit Hooks*: "one
untracked file parks `homelab-checkout-sync`"). The inverse also hides: a tool that writes a root
file nobody expects, e.g. a `.pytest_cache` or a `site/` from a bare `mkdocs build`, sits there
ignored and unexplained.

Run: uv run pytest tests/repo/suite/test_root_entries_are_tracked_or_expected.py
"""

from _helpers import REPO
from lib.proc_testing import run
from lib.worktree_label import write_label
from validate.root_ignored_files import LOCAL_ONLY


def _tracked_root_entries() -> set[str]:
    listed = run(["git", "ls-files", "-z"], cwd=REPO, check=True).stdout
    return {rel.split("/", 1)[0] for rel in listed.split("\0") if rel}


def unexpected(root_entries: set[str], tracked: set[str]) -> list[str]:
    return sorted(root_entries - tracked - LOCAL_ONLY - {".git"})


def test_every_root_entry_is_tracked_or_expected():
    tracked = _tracked_root_entries()
    assert {
        "k8s",
        "estate",
        "secrets",
        "tests",
        "scripts",
        "pyproject.toml",
    } <= tracked
    on_disk = {p.name for p in REPO.iterdir()}
    assert unexpected(on_disk, tracked) == [], (
        "root entries git neither tracks nor this guard expects — add the file to "
        "`.gitignore`'s allow-list and commit it, or name it in LOCAL_ONLY (scripts/validate/root_ignored_files.py) with a reason"
    )


def test_a_worktree_label_is_an_expected_root_entry(tmp_path):
    write_label(tmp_path, "Tune the hallway lights")
    on_disk = {p.name for p in tmp_path.iterdir()}
    assert on_disk
    assert unexpected(on_disk | {"scripts"}, {"scripts"}) == []


def test_a_stray_root_entry_is_flagged():
    assert unexpected({"scripts", ".venv", "stray.txt"}, {"scripts"}) == ["stray.txt"]
    assert unexpected({"scripts", ".venv"}, {"scripts"}) == []
