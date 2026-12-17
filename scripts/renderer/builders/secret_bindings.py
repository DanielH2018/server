"""Where a builder module binds each name, for the secret-use check's rules.

`secret_uses.refused_uses` and `secret_state` both follow a value through the names it is
bound to. `Bindings` reads every binding of a module once: the scope that binds each name,
the value each plain assignment stores, and whether every binding of a name builds a new
object, which a fill into that name may then change.
"""

import ast
from collections.abc import Iterator, Mapping

SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
NEW = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
CONSTRUCTORS = {"dict", "list", "set"}


class Bindings:
    """Where a module binds each name, and whether each binding builds a new object."""

    def __init__(self, tree: ast.Module) -> None:
        """Read every binding in `tree`, a builder module's syntax tree.

        `parent` maps each node to the node that holds it, and `scope` to the function,
        lambda or module whose names it binds.
        """
        self.tree = tree
        self.parent: dict[ast.AST, ast.AST] = {}
        self.scope: dict[ast.AST, ast.AST] = {}
        self._index(tree, tree)
        # Each name a scope binds, mapped to the value each binding of it there stores,
        # or None for one that stores no value an assignment names.
        self.values: dict[tuple[ast.AST, str], list[ast.expr | None]] = {}
        self.declared: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Global | ast.Nonlocal):
                self.declared.update(node.names)
            for name, value in binds(node, self.parent):
                key = (self.scope[node], name)
                self.values.setdefault(key, []).append(value)
        self.bound = {name for _, name in self.values}

    def _index(self, node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.parent[child] = node
            self.scope[child] = scope
            if not isinstance(child, SCOPES):
                self._index(child, scope)
                continue
            self._index(child, child)
            # A default is evaluated where the function is defined.
            arguments = child.args
            for default in [*arguments.defaults, *filter(None, arguments.kw_defaults)]:
                self.scope[default] = scope
                self._index(default, scope)

    def enclosing(self, scope: ast.AST) -> Iterator[ast.AST]:
        """`scope`, then each scope around it, out to the module."""
        while scope is not self.tree:
            yield scope
            scope = self.scope[scope]
        yield scope

    def binder(self, name: ast.Name) -> tuple[ast.AST, str] | None:
        """The scope that binds what `name` reads, with the name, or None for a builtin."""
        for scope in self.enclosing(self.scope[name]):
            if (scope, name.id) in self.values:
                return scope, name.id
        return None

    def is_new(self, node: ast.expr) -> bool:
        """Whether `node` is a name that each of its bindings sets to a new object.

        A new object is a display, a comprehension, or a call of `dict`, `list` or `set`
        that the module never rebinds.
        """
        if not isinstance(node, ast.Name) or node.id in self.declared:
            return False
        key = self.binder(node)
        return key is not None and all(map(self._builds, self.values[key]))

    def _builds(self, value: ast.expr | None) -> bool:
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            name = value.func.id
            return name in CONSTRUCTORS and name not in self.bound
        return isinstance(value, NEW)


def binds(
    node: ast.AST, parent: Mapping[ast.AST, ast.AST]
) -> list[tuple[str, ast.expr | None]]:
    """Each name `node` binds, with the value an assignment of the name alone stores."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        statement = parent[node]
        if isinstance(statement, ast.AugAssign):
            return []
        if isinstance(statement, ast.Assign) and node in statement.targets:
            return [(node.id, statement.value)]
        if isinstance(statement, ast.AnnAssign):
            return [(node.id, statement.value)]
        return [(node.id, None)]
    if isinstance(node, ast.arg):
        return [(node.arg, None)]
    if isinstance(node, ast.alias):
        return [(node.asname or node.name.partition(".")[0], None)]
    named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)
    if isinstance(node, (*named, ast.MatchAs, ast.MatchStar)) and node.name:
        return [(node.name, None)]
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [(node.rest, None)]
    return []
