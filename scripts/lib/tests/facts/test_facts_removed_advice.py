"""The removed-name advice: a live doc or a comment naming an identifier the branch removed.

These two classes block nothing. `repo_guards.py` prints them through `vanished_advice`, so
each fixture drives that path. `test_facts_lint_vanished.py` holds the class that blocks.
"""

from lib.facts.lint import changed_units, lint_sections, vanished_advice
from lib.git_testing import commit, git, init_repo

_DEFAULTS = "kuma/defaults/main.yml"
_RUNBOOK = "docs/kuma.md"
_TASKS = "kuma/tasks/main.yml"
_OLD = "kuma_maintenance_window_timezone: Atlantic/Reykjavik\nkuma_port: 3001\n"
_NEW = "kuma_maint_tz: Atlantic/Reykjavik\nkuma_port: 3001\n"
_SENTENCE = "## Window\nThe window runs in `kuma_maintenance_window_timezone`.\n"
_COMMENT = "# Reads kuma_maintenance_window_timezone for the window.\nport: 1\n"
_NAME = "  kuma_maintenance_window_timezone: "


def _renamed(tmp_path, **base_files):
    """A repo whose `base` branch holds the old name, with the rename staged on top of it."""
    repo = init_repo(tmp_path)
    commit(repo, "base", **{_DEFAULTS: _OLD, **base_files})
    git(repo, "branch", "base")
    (repo / _DEFAULTS).write_text(_NEW)
    git(repo, "add", "-A")
    return repo


def _advised(repo):
    """The advice's name lines, without its count line."""
    return (vanished_advice(repo, "base") or "").splitlines()[1:]


def _blocking(repo):
    return lint_sections(repo, changed_units(repo, "base"), since="base")


def test_a_live_doc_naming_a_removed_variable_is_advised_and_blocks_nothing(tmp_path):
    repo = _renamed(tmp_path, **{_RUNBOOK: _SENTENCE})
    assert _advised(repo) == [_NAME + "docs/kuma.md#Window"]
    assert _blocking(repo) == []


def test_a_comment_naming_a_variable_the_branch_removed_is_advised(tmp_path):
    repo = _renamed(tmp_path, **{_TASKS: _COMMENT})
    assert _advised(repo) == [_NAME + "kuma/tasks/main.yml:1"]
