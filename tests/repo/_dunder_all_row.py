"""The census row that keeps `__all__` to the names a module re-exports."""

import ast

from _row_table import Census, Subject, tracked


def _defined(node: ast.stmt) -> set[str]:
    """The names one module-scope statement defines, an import apart."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = [node.target]
    elif isinstance(node, ast.TypeAlias):
        targets = [node.name]
    return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}


def _own_names_listed(subject: Subject) -> list[str]:
    """Each name in `__all__` that the module itself defines."""
    try:
        body = ast.parse(subject.text).body
    except SyntaxError:
        return []
    defined = {name for node in body for name in _defined(node)}
    return [
        f"line {entry.lineno}: {entry.value}"
        for node in body
        if isinstance(node, ast.Assign) and "__all__" in _defined(node)
        for entry in ast.walk(node.value)
        if isinstance(entry, ast.Constant) and entry.value in defined
    ]


DUNDER_ALL_LISTS_ONLY_REEXPORTS = Census(
    name="dunder-all-lists-only-re-exports",
    reason=(
        "Nothing here imports `*`, so `__all__` has one job: it tells the linter that an "
        "import is a re-export. A name the module defines gains nothing from it, and vulture "
        "reads the entry as a use, so a dead function stays. Take the name out of the list."
    ),
    # A file under `job_files/` ships in Jobs' ConfigMaps, so an edit to one re-runs them.
    files=lambda: [rel for rel in tracked("*.py") if "/job_files/" not in rel],
    offence=_own_names_listed,
    red=(
        Subject("a.py", '__all__ = ["f"]\n\n\ndef f(): ...\n'),
        Subject("b.py", 'from x import y\n\nLIMIT = 1\n__all__ = ["LIMIT", "y"]\n'),
    ),
    green=(Subject("a.py", 'from x import y\n\n__all__ = ["y"]\n\n\ndef f(): ...\n'),),
    must_find=frozenset({"scripts/lib/worktrees.py", "scripts/lib/render_guard.py"}),
)
