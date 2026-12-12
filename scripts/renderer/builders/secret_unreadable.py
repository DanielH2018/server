"""The syntax `secret_uses.refused_uses` refuses whatever value it is handed.

Each form reaches a value where the check cannot read which one. A formatter interpolates by
a template, and a value the check does not track may still hold a secret, as `locals()` does.
So every call of a formatter in `FORMATTERS` is refused, unless each value it is handed is a
literal. So is a formatter bound or passed as a value, imported under another name, or named
by a string as `getattr(s, "format")` names one. `locals()`, `globals()`, `vars()`,
`__builtins__`, `inspect.getmembers()`, an object's `__dict__`, a function's `__globals__` and
`__closure__`, a frame's `f_locals` and `f_globals`, and `gc`, whose referrers and objects
hold every variable, read a variable by its name. So each is refused too, and so is a string
handed to a call that names one, as `getattr(f, "__globals__")` does. So is `getattr` or one of its kin handed a
name that is no literal string, or bound or passed as a value, because the check cannot read
which attribute it reads.
"""

import ast
from collections.abc import Iterator, Mapping

FORMATTERS = {
    "format",
    "format_map",
    "vformat",
    "_vformat",
    "format_field",
    "formatMessage",
    "__format__",
}
_INTROSPECTION = {
    "locals",
    "globals",
    "vars",
    "__builtins__",
    "__dict__",
    "getmembers",
    "getmembers_static",
    "f_locals",
    "f_globals",
    "__globals__",
    "__closure__",
    "cell_contents",
    "gc",
    "get_referrers",
    "get_referents",
    "get_objects",
}
# Each reads an attribute by the names its arguments in this slice hold.
BY_NAME = {
    "getattr": slice(1, 2),
    "getattr_static": slice(1, 2),
    "__getattribute__": slice(-1, None),
    "attrgetter": slice(None),
    "methodcaller": slice(0, 1),
}


def unreadable(tree: ast.Module, parent: Mapping[ast.AST, ast.AST]) -> Iterator[str]:
    """Each formatter and each read of a variable by its name in `tree`, as `line N: what`.

    Args:
        tree: A builder module's syntax tree.
        parent: The node that holds each node of `tree`.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.alias) and _renames_a_formatter(node):
            yield (
                f"line {node.lineno}: {node.name} is imported as {node.asname}, "
                "where the check cannot follow it"
            )
        if not isinstance(node, ast.expr):
            continue
        if isinstance(node, ast.Call) and _calls_a_formatter(node):
            yield (
                f"line {node.lineno}: {ast.unparse(node.func)}() interpolates "
                "where the check cannot read; write an f-string"
            )
        if _names_a_formatter(node, parent.get(node)):
            yield (
                f"line {node.lineno}: a formatter is passed or bound as a value, "
                "where the check cannot read what it is called with"
            )
        if (read := _reads_by_name(node, parent.get(node))) is not None:
            yield (
                f"line {node.lineno}: {read} reads a variable by its name, "
                "where the check cannot follow it"
            )
        if isinstance(node, ast.Call) and _reads_a_computed_name(node):
            yield (
                f"line {node.lineno}: {callee(node.func)} reads an attribute by a name "
                "the check cannot read"
            )
        if _valued(node, parent.get(node)) in BY_NAME:
            yield (
                f"line {node.lineno}: {callee(node)} is passed or bound as a value, "
                "where the check cannot read the name it is handed"
            )


def callee(function: ast.expr) -> str | None:
    """The name a call of `function` calls: `f` for `f()` and `s.f()`."""
    if isinstance(function, ast.Name):
        return function.id
    return function.attr if isinstance(function, ast.Attribute) else None


def _reads_by_name(node: ast.expr, parent: ast.AST | None) -> str | None:
    """The introspection `node` names, as a name, an attribute or a string a call is handed."""
    if isinstance(node, ast.Constant) and isinstance(parent, ast.Call | ast.keyword):
        named = node.value if isinstance(node.value, str) else None
    else:
        named = callee(node)
    return named if named in _INTROSPECTION else None


def _calls_a_formatter(call: ast.Call) -> bool:
    """Whether `call` calls a formatter on a value that is not a literal."""
    if callee(call.func) not in FORMATTERS:
        return False
    handed = [*call.args, *(keyword.value for keyword in call.keywords)]
    if isinstance(call.func, ast.Attribute):
        handed.append(call.func.value)
    return not all(isinstance(value, ast.Constant) for value in handed)


def _renames_a_formatter(alias: ast.alias) -> bool:
    name = alias.name.rpartition(".")[2]
    renamed = alias.asname not in (None, name)
    return renamed and name in FORMATTERS | _INTROSPECTION | BY_NAME.keys()


def _reads_a_computed_name(call: ast.Call) -> bool:
    """Whether `call` reads an attribute by a name that is no literal string."""
    names = BY_NAME.get(callee(call.func) or "")
    if names is None:
        return False
    given = call.args[names]
    literal = [isinstance(n, ast.Constant) and isinstance(n.value, str) for n in given]
    return not literal or not all(literal)


def _names_a_formatter(node: ast.expr, parent: ast.AST | None) -> bool:
    """Whether `node` reaches a formatter other than by calling it where it is named.

    That covers `s.format` and `format` bound or passed as a value, and a formatter named
    by a string, as `getattr(s, "format")` names one.
    """
    if isinstance(node, ast.Constant):
        passed = isinstance(parent, ast.Call | ast.keyword)
        return node.value in FORMATTERS and passed
    return _valued(node, parent) in FORMATTERS


def _valued(node: ast.expr, parent: ast.AST | None) -> str | None:
    """The name `node` reads when it is a value, as `f` in `g = f` or `s.f` in `map(s.f, v)`.

    None when `node` is called where it is named, or names nothing.
    """
    if isinstance(parent, ast.Call) and parent.func is node:
        return None
    if isinstance(node, ast.Name):
        return node.id if isinstance(node.ctx, ast.Load) else None
    return node.attr if isinstance(node, ast.Attribute) else None
