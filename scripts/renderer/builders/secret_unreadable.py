"""The syntax `secret_uses.refused_uses` refuses whatever value it is handed.

Each form reaches a value where the check cannot read which one. A formatter interpolates by
a template, and a value the check does not track may still hold a secret, as `locals()` does.
So every call of `format()`, `.format()`, `.format_map()`, `.vformat()` and `.format_field()`
is refused, whatever it takes, and so is a formatter bound or passed as a value, or named by a
string as `getattr(s, "format")` names one. `locals()`, `globals()`, `vars()` and a frame's
`f_locals` and `f_globals` read a variable by its name, so each is refused too.
"""

import ast
from collections.abc import Iterator, Mapping

FORMATTERS = {"format", "format_map", "vformat", "format_field", "__format__"}
_INTROSPECTION = {"locals", "globals", "vars", "f_locals", "f_globals"}


def unreadable(tree: ast.Module, parent: Mapping[ast.AST, ast.AST]) -> Iterator[str]:
    """Each formatter and each read of a variable by its name in `tree`, as `line N: what`.

    Args:
        tree: A builder module's syntax tree.
        parent: The node that holds each node of `tree`.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr):
            continue
        if isinstance(node, ast.Call) and callee(node.func) in FORMATTERS:
            yield (
                f"line {node.lineno}: {ast.unparse(node.func)}() interpolates "
                "where the check cannot read; write an f-string"
            )
        if _names_a_formatter(node, parent.get(node)):
            yield (
                f"line {node.lineno}: a formatter is passed or bound as a value, "
                "where the check cannot read what it is called with"
            )
        if callee(node) in _INTROSPECTION:
            yield (
                f"line {node.lineno}: {callee(node)} reads a variable by its name, "
                "where the check cannot follow it"
            )


def callee(function: ast.expr) -> str | None:
    """The name a call of `function` calls: `f` for `f()` and `s.f()`."""
    if isinstance(function, ast.Name):
        return function.id
    return function.attr if isinstance(function, ast.Attribute) else None


def _names_a_formatter(node: ast.expr, parent: ast.AST | None) -> bool:
    """Whether `node` reaches a formatter other than by calling it where it is named.

    That covers `s.format` and `format` bound or passed as a value, and a formatter named
    by a string, as `getattr(s, "format")` and `str.__dict__["format"]` name one.
    """
    called = isinstance(parent, ast.Call) and parent.func is node
    if isinstance(node, ast.Attribute):
        return node.attr in FORMATTERS and not called
    if isinstance(node, ast.Name):
        loaded = isinstance(node.ctx, ast.Load)
        return node.id in FORMATTERS and loaded and not called
    if isinstance(node, ast.Constant):
        key = isinstance(parent, ast.Subscript) and parent.slice is node
        passed = isinstance(parent, ast.Call | ast.keyword) or key
        return node.value in FORMATTERS and passed
    return False
