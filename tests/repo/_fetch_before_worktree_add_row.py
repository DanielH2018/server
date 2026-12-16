"""The fetch-before-worktree-add census row: that fetch starts no background maintenance.

`test_census_rows_layout.py` runs it, because `test_census_rows_python.py` is at the cap for a
test module.
"""

import re

from _helpers import is_test_file
from _row_table import REPO, Census, Subject, tracked

ADDS_A_WORKTREE = re.compile(r'"worktree",\s*"add"|\} worktree add ')
BARE_FETCH = re.compile(
    r'"fetch",\s*"(?!--no-auto-maintenance")|\} fetch (?!--no-auto-maintenance)'
)


def _bare_fetches(subject: Subject) -> list[str]:
    return [
        f"line {subject.text.count(chr(10), 0, found.start()) + 1}: {found.group()}"
        for found in BARE_FETCH.finditer(subject.text)
    ]


def _modules_that_add_worktrees() -> list[str]:
    return [
        rel
        for rel in tracked("scripts/*.py", "hosts/*.py")
        if not is_test_file(REPO / rel)
        and ADDS_A_WORKTREE.search((REPO / rel).read_text())
    ]


FETCH_BEFORE_WORKTREE_ADD = Census(
    name="fetch-before-worktree-add-starts-no-maintenance",
    reason=(
        "`git fetch` starts `git maintenance run --auto --detach`. Under git's geometric "
        "strategy, the default in git 2.56, that prunes every `.git/worktrees/` entry with no "
        "`gitdir` file. `git worktree add` makes the entry before that file, so an add right "
        "after a fetch can lose its entry and fail. Pass `--no-auto-maintenance` first."
    ),
    files=_modules_that_add_worktrees,
    offence=_bare_fetches,
    red=(
        Subject("a.py", 'git("fetch", "-q", "origin", "master")'),
        Subject("a.py", 'git(\n    "fetch",\n    "-q",\n)'),
        Subject("a.py", 'f"git -C {checkout} fetch origin"'),
    ),
    green=(
        Subject("a.py", 'git("fetch", "--no-auto-maintenance", "-q", "origin")'),
        Subject("a.py", 'f"git -C {checkout} fetch --no-auto-maintenance origin"'),
    ),
    min_matches=5,
    must_find=frozenset(
        {"scripts/deploy_tools/land_lib/fresh.py", "scripts/dev/fanout_lib/launch.py"}
    ),
    allow={
        "hosts/lib/host_package_builder.py": (
            "reads CI's verdict over the network between its fetch and its add, so the "
            "maintenance has ended"
        ),
    },
)
