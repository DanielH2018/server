"""What a builder may change besides the values it builds, for `secret_uses.refused_uses`.

A role's builder runs in the renderer's process, so a change to anything the renderer shares
changes what the renderer does after the builder returns. `cp.deepcopy = flip` at a
builder's top level makes `role.texts` copy every manifest through `flip`, which ships each
secret changed whatever the builder did with it. `shared_changes` refuses each route to
such a change in a role's builder:

- an import of anything but `STDLIB`, or a `from` import of anything but `LIBRARY` and
  the modules under `renderer.builders` and `renderer.template_filters`, other than
  `source`. So `sys`, `gc`, `importlib`, `builtins`, `copy`, and the renderer's modules
  that run a process or load code are out of reach. `source.refusals` drops a builder's
  relative imports of its own parts before the check reads it;
- a store onto an attribute or a delete of one, wherever it roots. No builder stores one;
- an item store or delete, an augmented assignment, or a call of `MUTATORS`, a dunder or
  a method named `add_...`, `register...` or `set_...`, whose target roots at a name an
  import binds, at a call, or at a name the module never binds, as a builtin is, or at a
  name an assignment binds to a path from one of those, as `d = yaml.SafeDumper` does;
- a read of a dunder attribute, and a dunder named by a string handed to `getattr` or one
  of its kin. They reach a function's globals, a class's subclasses and a builtin's module;
- a class with a base, a keyword, a decorator or a dunder of its own, and a call of `type`
  with other than one argument. Such a class can rewrite what copying, iterating or
  formatting an instance does, as a `__deepcopy__` that edits its memo does;
- a call or a value of a name in `REFUSED`, and a string handed to `getattr` that names one.
  They run text as code, run a builder's source unchecked, or set an attribute or import
  a module by a name.

A library module is the renderer's own code, which loads builders by writing `sys.modules`,
so `shared_changes` reads only a role's builder. `source.loaded` runs it again before it
runs a builder, for a caller that skips `role.build`.

A fill makes the name it fills a holder: `d["k"] = v`, `d.update(v)`, `d |= v` and
`for d["k"] in v`. The check follows names, not objects, so a fill through a second name for
an object, or into an object a call returned, leaves every other name for that object
untracked. `unfollowed_fills` refuses a fill that hands a secret, text or a holder to
anything but a name whose every binding is a new display or comprehension, or a call
of `dict`, `list` or `set`.
"""

import ast
from collections.abc import Callable, Iterator, Mapping

from renderer.builders.secret_kinds import Kind, call_arguments, tracked
from renderer.builders.secret_unreadable import BY_NAME, callee

# Each call of one fills the object it is a method of.
FILLERS = {"append", "extend", "insert", "add", "update", "setdefault"}
MUTATORS = FILLERS | {
    "pop",
    "popitem",
    "clear",
    "remove",
    "discard",
    "sort",
    "reverse",
}
STDLIB = {"__future__", "collections.abc", "hashlib", "json", "pathlib", "textwrap"}
LIBRARY = {
    "lib.guard_jinja_env",
    "lib.json_types",
    "lib.longhorn_lib.longhorn_backups",
    "lib.role_files",
    "lib.yaml_fast",
    "renderer.renderer_lib.digest8",
    "renderer.renderer_lib.digest_job",
    "renderer.renderer_lib.manifest_yaml",
}
REFUSED = {
    "exec",
    "eval",
    "compile",
    "breakpoint",
    "setattr",
    "delattr",
    "__import__",
    "import_module",
    "loaded",
}
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_PACKAGES = ("renderer.builders.", "renderer.template_filters.")
_SETTERS = ("add_", "register", "set_")
_NEW = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
_CONSTRUCTORS = {"dict", "list", "set"}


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
        self.imported: set[tuple[ast.AST, str]] = set()
        self.declared: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Global | ast.Nonlocal):
                self.declared.update(node.names)
            for name, value in _binds(node, self.parent):
                key = (self.scope[node], name)
                self.values.setdefault(key, []).append(value)
                if isinstance(node, ast.alias):
                    self.imported.add(key)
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
            return name in _CONSTRUCTORS and name not in self.bound
        return isinstance(value, _NEW)

    def is_shared(self, target: ast.expr) -> bool:
        """Whether `target` roots at an import, a call or a name the module never binds.

        A name an assignment binds to a path that roots at one of those, other than through
        a call, as `d = yaml.SafeDumper` binds `d`, roots there too.
        """
        return self._roots_shared(target, set())

    def _roots_shared(self, target: ast.expr, seen: set[tuple[ast.AST, str]]) -> bool:
        while isinstance(target, ast.Attribute | ast.Subscript):
            target = target.value
        if not isinstance(target, ast.Name):
            return True
        key = self.binder(target)
        if key is None or key in self.imported:
            return True
        if key in seen:
            return False
        seen.add(key)
        paths = (ast.Name, ast.Attribute, ast.Subscript)
        bound = [v for v in self.values[key] if isinstance(v, paths)]
        return any(self._roots_shared(v, seen) for v in bound)


def shared_changes(bindings: Bindings) -> Iterator[str]:
    """Each change in a role's builder to what the renderer shares, as `line N: what`."""
    parent = bindings.parent
    for node in ast.walk(bindings.tree):
        if not isinstance(node, ast.stmt | ast.expr | ast.alias):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom) and not _importable(node):
            yield (
                f"line {node.lineno}: a builder imports only "
                + ", ".join(sorted(STDLIB | LIBRARY))
                + ", and from renderer.builders and renderer.template_filters"
            )
        if isinstance(node, ast.Attribute) and isinstance(
            node.ctx, ast.Store | ast.Del
        ):
            yield f"line {node.lineno}: a builder stores onto no attribute"
        changed = _changed(node)
        if changed is not None and bindings.is_shared(changed):
            yield f"line {node.lineno}: a builder changes no object it did not build"
        if _names_a_dunder(node, parent.get(node)):
            yield f"line {node.lineno}: a builder reads no dunder attribute"
        if isinstance(node, ast.ClassDef) and _customises(node):
            yield (
                f"line {node.lineno}: a builder's class takes no base, keyword, "
                "decorator or dunder"
            )
        if _builds_a_class(node):
            yield f"line {node.lineno}: a builder calls type() with one argument"
        if _names_a_refused(node, parent.get(node)):
            yield (
                f"line {node.lineno}: a builder neither runs text as code nor sets or "
                "imports by a name"
            )


def unfollowed_fills(
    bindings: Bindings, kind: Callable[[ast.expr], Kind | None]
) -> Iterator[str]:
    """Each fill that hands a tracked value to what a name a display bound does not hold."""
    for node in ast.walk(bindings.tree):
        for filled, values in _fills(node):
            if any(tracked(kind(v)) for v in values) and not bindings.is_new(filled):
                yield (
                    f"line {filled.lineno}: a secret fills what the check cannot follow; "
                    "fill a name bound to a new display"
                )


def _binds(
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


def _fills(node: ast.AST) -> list[tuple[ast.expr, list[ast.expr]]]:
    """What `node` fills, each with the values it fills it with."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        filled = node.func.attr in FILLERS
        return [(node.func.value, call_arguments(node))] if filled else []
    if isinstance(node, ast.AugAssign):
        return [(node.target, [node.value])]
    if isinstance(
        node, ast.Assign | ast.AnnAssign | ast.For | ast.AsyncFor | ast.comprehension
    ):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = (
            node.iter
            if isinstance(node, ast.For | ast.AsyncFor | ast.comprehension)
            else node.value
        )
        items = [
            s for t in targets for s in ast.walk(t) if isinstance(s, ast.Subscript)
        ]
        stored = [s for s in items if isinstance(s.ctx, ast.Store)]
        return [(s.value, [value]) for s in stored if value is not None]
    return []


def _changed(node: ast.AST) -> ast.expr | None:
    """The object `node` changes in place, other than by storing onto an attribute."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store | ast.Del):
        return node.value
    if isinstance(node, ast.AugAssign):
        return node.target
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        method = node.func.attr
        changes = (
            method in MUTATORS or method.startswith(_SETTERS) or _is_dunder(method)
        )
        return node.func.value if changes else None
    return None


def _importable(node: ast.Import | ast.ImportFrom) -> bool:
    if isinstance(node, ast.Import):
        return all(alias.name in STDLIB for alias in node.names)
    module = node.module or ""
    if node.level or _allowed(module):
        return True
    return all(_allowed(f"{module}.{alias.name}") for alias in node.names)


def _allowed(module: str) -> bool:
    if module == "renderer.builders.source":
        return False
    return module in STDLIB | LIBRARY or module.startswith(_PACKAGES)


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def _named(node: ast.AST, parent: ast.AST | None) -> str:
    """The attribute `node` is a string naming, handed to `getattr` or one of its kin."""
    getter = isinstance(parent, ast.Call) and callee(parent.func) in BY_NAME
    if getter and isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _names_a_dunder(node: ast.AST, parent: ast.AST | None) -> bool:
    """Whether `node` reads a dunder attribute, or names one to `getattr` or its kin."""
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
        return _is_dunder(node.attr)
    return _is_dunder(_named(node, parent))


def _customises(node: ast.ClassDef) -> bool:
    """Whether a class may rewrite what an instance does when copied, iterated or formatted."""
    if node.bases or node.keywords or node.decorator_list:
        return True
    defined = [
        n.name if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) else n.id
        for statement in node.body
        for n in (statement, *ast.walk(statement))
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        or (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    ]
    return any(map(_is_dunder, defined))


def _builds_a_class(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        return False
    return node.func.id == "type" and len(node.args) + len(node.keywords) != 1


def _names_a_refused(node: ast.AST, parent: ast.AST | None) -> bool:
    """Whether `node` names a function of `REFUSED`, by a name, an import or `getattr`."""
    if isinstance(node, ast.Name | ast.Attribute):
        return callee(node) in REFUSED
    if isinstance(node, ast.alias):
        return node.name.rpartition(".")[2] in REFUSED
    return _named(node, parent) in REFUSED
