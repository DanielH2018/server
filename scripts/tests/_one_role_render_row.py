"""The census row that refuses a loop over the whole k8s render that keeps one role.

Such a loop reads every role's files, so the affected-test table charges the module with the
whole tree. The row sits in its own module because `test_census_rows_test_renders.py` is at
the cap for a test module.
"""

import ast
import re

from _collection_render_rules import render_imports
from _row_table import Census, Subject, parse
from _test_module_rules import pytest_only_modules


_WHOLE_RENDERS = frozenset({"rendered_docs", "rendered_texts"})


def _keeps_one_role(test: ast.expr, role: str) -> bool:
    """Whether `test` holds only entries whose `role` equals one name or literal."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_keeps_one_role(value, role) for value in test.values)
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == role
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and isinstance(test.comparators[0], (ast.Constant, ast.Name, ast.Attribute))
    )


def one_role_whole_renders(source: str) -> list[str]:
    """Each loop over `rendered_docs()` or `rendered_texts()` that keeps a single role.

    A comprehension counts through its `if`, a `for` loop through an `if` that opens its body.
    """
    if not _WHOLE_RENDERS.intersection(re.findall(r"\w+", source)):
        return []
    found = []
    for node in ast.walk(parse(source)):
        if isinstance(node, ast.comprehension):
            target, source_call, tests = node.target, node.iter, node.ifs
        elif isinstance(node, ast.For):
            target, source_call = node.target, node.iter
            tests = [s.test for s in node.body[:1] if isinstance(s, ast.If)]
        else:
            continue
        if not (
            isinstance(source_call, ast.Call)
            and ast.unparse(source_call.func).rsplit(".", 1)[-1] in _WHOLE_RENDERS
            and isinstance(target, ast.Tuple)
            and target.elts
            and isinstance(target.elts[0], ast.Name)
        ):
            continue
        if any(_keeps_one_role(test, target.elts[0].id) for test in tests):
            found.append(f"line {source_call.lineno}: {ast.unparse(source_call)}")
    return found


ONE_ROLE_RENDERS = Census(
    name="tests-render-only-the-role-they-read",
    reason=(
        "A loop over `rendered_docs()` or `rendered_texts()` that keeps one role reads every "
        "role's files, so the affected-test table selects the module on a change to any "
        "role. Read `_k8s_render.role_docs(role)` or `role_texts(role)`, which render that "
        "role alone when no shared render exists. The detector sees an `==` test on the "
        "loop's first tuple element; a role kept by `in` or `!=` passes it."
    ),
    files=pytest_only_modules,
    offence=lambda s: one_role_whole_renders(s.text),
    count=lambda s: bool(render_imports(s.text)),
    red=(
        Subject(
            "a.py",
            "from _k8s_render import rendered_docs\n"
            "D = [d for r, _, d in rendered_docs() if r == 'qui' and d['kind']]\n",
        ),
        Subject(
            "b.py",
            "import _k8s_render as k\ndef f():\n"
            "    for role, t, text in k.rendered_texts():\n"
            "        if role == ROLE:\n            return text\n",
        ),
    ),
    green=(
        Subject(
            "a.py",
            "from _k8s_render import role_docs\n"
            "D = [d for _, _, d in role_docs('qui') if d['kind']]\n",
        ),
        Subject(
            "b.py",
            "from _k8s_render import rendered_docs\n"
            "D = [d for r, _, d in rendered_docs() if r in ('a', 'b')]\n",
        ),
        Subject(
            "c.py",
            "from _k8s_render import rendered_docs\n"
            "D = [d for _, _, d in rendered_docs() if d['kind'] == 'Service']\n",
        ),
    ),
    must_find=frozenset(
        {
            "tests/services/homepage/_homepage_config.py",
            "tests/k8s/alloy/_alloy_pods_pipeline.py",
        }
    ),
)
