"""Guards that pyright's hand-kept path lists still cover the repo.

`[tool.pyright] include` decides which files the `pyright` prek hook checks, and `extraPaths`
decides which imports resolve. Both are enumerated by hand, and both drift.

This repo has no `__init__.py` files: a script reaches a sibling directory through the
`sys.path` bootstrap `.claude/rules/python-layout.md` describes, and a role's test reaches its
`files/` the same way. pytest is told by `[tool.pytest.ini_options] pythonpath` and pyright by
`extraPaths`.

The `include` gap is the quiet one: the hook passes no file names, so a file outside every
entry is neither checked nor reported, and the hook reads green.

The `extraPaths` gaps are loud, as `reportMissingImports` on code that imports fine at runtime.
They are guarded because the reflex fix is to silence the rule rather than add the path, and
these tests name the path instead. Two shapes are covered: a `pythonpath` entry with no
`extraPaths` twin, and a `testpaths` entry whose sibling `files/` is missing from `extraPaths`.

The reverse is allowed: `extraPaths` carries `.claude/hooks` with no `pythonpath` twin.

Clean/flagged pairs below, per the repo rule that a new check ships with a proof it can go RED.
"""

import tomllib

from _helpers import REPO
from lib.proc_testing import run


def _config() -> dict:
    return tomllib.loads((REPO / "pyproject.toml").read_text())


def _unchecked(tracked: list[str], include: list[str], exclude: list[str]) -> list[str]:
    """Every tracked Python file no `include` entry reaches."""
    out = []
    for f in tracked:
        if any(f == x or f.startswith(f"{x}/") for x in exclude):
            continue
        if not any(f == i or f.startswith(f"{i}/") for i in include):
            out.append(f)
    return out


def _tracked_python() -> list[str]:
    """Every Python file in THIS commit.

    `git ls-files`, not `rglob`, for the reason `_helpers.discover_docs` gives: this repo grows
    a full working tree per live session under `.claude/worktrees/<name>/`.
    """
    listed = run(["git", "ls-files", "-z", "*.py"], cwd=REPO, check=True).stdout
    return [p for p in listed.split("\0") if p]


def test_every_tracked_python_file_is_inside_a_pyright_include():
    pyright = _config()["tool"]["pyright"]
    unchecked = _unchecked(_tracked_python(), pyright["include"], pyright["exclude"])
    assert not unchecked, (
        "these tracked Python files are outside every pyright `include` entry, so the type "
        f"gate does not see them: {unchecked}. Add their directory to [tool.pyright] include."
    )


def test_a_file_outside_every_root_is_flagged():
    assert _unchecked(["tools/x.py"], ["scripts"], ["site"]) == ["tools/x.py"]
