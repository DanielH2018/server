"""Which of a PR's new tests still pass with its code changes taken out.

WHY. A test that passes on the code as it stood before the fix cannot be checking what the
fix changed, and a reviewer can only find an implementer test that "passes on the unchanged
code" by reading it. This module finds such a test by running it.

HOW. In a clean clone of HEAD (`hardened_runs.clone_at`), every file the PR changed outside its
tests goes back to the merge base, and a file the PR added is deleted. The tests stay at HEAD.
The modules holding the PR's new test nodes then run, and the new nodes that pass are
reported. A node whose module no longer imports errors rather than passes, and
`--continue-on-collection-errors` keeps that from stopping the rest. A test the PR only moved to
another file or class is not new.

It reports and never refuses. A regression guard for behaviour the fix keeps passes on the
base legitimately, so the reviewer gets the list as data and judges each test.
"""

import ast
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


from dev.fanout_lib.review.hardened_runs import (
    ORIGIN_MASTER,
    bare_git,
    clone_at,
    collect,
    outcomes,
    pytest_argv,
    worktree_git,
)
from dev.fanout_lib.review.processes import Runner


@dataclass
class BaseCheck:
    """What the check found: the PR's new test nodes, and those that pass without the fix."""

    new: int = 0
    passing: list[str] = field(default_factory=list)
    # Why the check could not run, "" when it ran.
    error: str = ""


def is_test_side(path: str) -> bool:
    """Whether `path` stays at HEAD: a test module, a conftest, or anything under `tests/`."""
    p = PurePosixPath(path)
    return (
        p.name.startswith("test_") or p.name == "conftest.py" or "tests" in p.parts[:-1]
    )


def unproven_tests(run: Runner, worktree: Path, start: str, head: str) -> BaseCheck:
    """Run the test nodes `start..head` adds against `start`'s code.

    Args:
        run: the process boundary.
        worktree: the batch worktree, cloned rather than run in.
        start: the merge base the PR's diff is taken from.
        head: the PR's head.
    """
    diff = worktree_git(
        run, worktree, "diff", "--name-only", "--no-renames", start, head
    )
    changed = diff.stdout.split()
    modules = [f for f in changed if PurePosixPath(f).name.startswith("test_")]
    if not any(f.endswith(".py") for f in modules):
        return BaseCheck()
    origin = worktree_git(
        run, worktree, "rev-parse", "--verify", "--quiet", f"{ORIGIN_MASTER}^{{commit}}"
    ).stdout.strip()
    with tempfile.TemporaryDirectory(prefix="base-check-") as tmp:
        tree = Path(tmp) / "head"
        error = clone_at(run, worktree, head, origin, tree)
        if error:
            return BaseCheck(error=error)
        present = [f for f in modules if f.endswith(".py") and (tree / f).is_file()]
        before = _nodes_at(run, tree, start, head, present)
        after, _ = collect(run, tree, present)
        added = after - before
        new = sorted(added - _moved(run, tree, start, modules, added))
        if not new:
            return BaseCheck()
        code = [f for f in changed if not is_test_side(f)]
        kept = _existing(run, tree, start, code)
        if kept:
            bare_git(run, tree, "checkout", start, "--", *kept)
        for path in set(code) - set(kept):
            (tree / path).unlink(missing_ok=True)
        # Modules, not node ids: pytest aborts the whole run on a node id whose module no longer
        # imports.
        files = sorted({node.split("::")[0] for node in new})
        proc = run(
            pytest_argv(
                tree, "-vv", "-rA", "--tb=no", "--continue-on-collection-errors", *files
            ),
            None,
        )
    seen = outcomes(proc.stdout)
    return BaseCheck(len(new), [n for n in new if seen.get(n) == "PASSED"])


def _existing(run: Runner, tree: Path, rev: str, paths: list[str]) -> list[str]:
    """The `paths` that exist at `rev`."""
    if not paths:
        return []
    listed = bare_git(run, tree, "ls-tree", "-r", "--name-only", rev, "--", *paths)
    return [f for f in listed.stdout.splitlines() if f]


def _moved(
    run: Runner, tree: Path, start: str, modules: list[str], added: set[str]
) -> set[str]:
    """The `added` nodes whose test left its place in `modules` at `start`, unchanged."""
    at_head = {
        f: _definitions((tree / f).read_text()) for f in modules if (tree / f).is_file()
    }
    left = {
        (place.rpartition("::")[2], body)
        for f in _existing(run, tree, start, modules)
        for place, body in _definitions(
            bare_git(run, tree, "show", f"{start}:{f}").stdout
        ).items()
        if place not in at_head.get(f, {})
    }
    moved = set()
    for node in added:
        file, _, rest = node.partition("::")
        place = rest.partition("[")[0]
        body = at_head.get(file, {}).get(place)
        if (place.rpartition("::")[2], body) in left:
            moved.add(node)
    return moved


def _definitions(source: str) -> dict[str, str]:
    """Each function of a test module by its place, `Class::name`, with its syntax tree.

    The tree holds the decorators, so a test that gained a case reads as changed.
    """
    found: dict[str, str] = {}

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for item in body:
            if isinstance(item, ast.ClassDef):
                walk(item.body, f"{prefix}{item.name}::")
            elif isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                found[prefix + item.name] = ast.dump(item)

    try:
        walk(ast.parse(source).body, "")
    except SyntaxError:
        return {}
    return found


def _nodes_at(
    run: Runner, tree: Path, start: str, head: str, modules: list[str]
) -> set[str]:
    """The node ids `modules` held at `start`, collected against HEAD's code."""
    old = _existing(run, tree, start, modules)
    if not old:
        return set()
    bare_git(run, tree, "checkout", start, "--", *old)
    try:
        nodes, _ = collect(run, tree, old)
    finally:
        bare_git(run, tree, "checkout", head, "--", *old)
    return nodes
