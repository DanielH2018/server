"""What a builder may change besides the values it builds, for `secret_uses.refused_uses`.

`isolation.run_builder` runs each role's builder in a child process, so a change the builder
makes to what the renderer shares reaches no other role and not the process that writes the
text. The builder's own documents still pass through the renderer's code in that child after
the change: a library shape such as `role.texts`, the f-string that writes a `SecretRef`,
and Jinja when it renders a payload. `cp.deepcopy = flip` at a builder's top level makes a
`role.texts` call in the builder copy its own secret through `flip`. `shared_changes`
refuses the routes to such a change that this list names, in a role's builder:

- an import of anything but `STDLIB`, or a `from` import of anything but `LIBRARY` and
  the modules under `renderer.builders` and `renderer.template_filters`, other than
  `isolation`. So `sys`, `gc`, `importlib`, `builtins`, `copy`, and the module that forks
  and loads builders are out of reach. `source.refusals` drops a builder's
  relative imports of its own parts before the check reads it;
- a store onto an attribute or a delete of one, wherever it roots. No builder stores one;
- an item store or delete, an augmented assignment, or a call of `MUTATORS`, a dunder or
  a method named `add_...`, `register...` or `set_...`, on a value that may be shared
  itself. `_Sharing` reads which are: a value an import reaches, an item or an attribute of
  whatever may hold one, and what a name, a parameter or a function's return is bound to
  from those. A display the builder fills holds what it is filled with, and a change to it
  changes only it. So does a call that changes a name each of whose bindings is a new
  display, whatever it is handed;
- a method that changes its object, passed or bound as a value or named to `getattr`, so
  each such change is a call on the object that `_Sharing` judges;
- a read of a dunder attribute, and a dunder named by a string handed to `getattr` or one
  of its kin. They reach a function's globals, a class's subclasses and a builtin's module;
- a class with a base, a keyword, a decorator or a dunder of its own, and a call of `type`
  with other than one argument. Such a class can rewrite what copying, iterating or
  formatting an instance does, as a `__deepcopy__` that edits its memo does;
- a call or a value of a name in `REFUSED`, and a string handed to `getattr` that names one.
  They run text as code, run a builder's source unchecked, or set an attribute or import
  a module by a name.

A library module is the renderer's own code, so `shared_changes` reads only a role's
builder.

A fill makes the name it fills a holder: `d["k"] = v`, `d.update(v)`, `d |= v` and
`for d["k"] in v`. The check follows names, not objects, so a fill through a second name for
an object, or into an object a call returned, leaves every other name for that object
untracked. `unfollowed_fills` refuses a fill that hands a secret, text or a holder to
anything but a name whose every binding is a new display or comprehension, or a call
of `dict`, `list` or `set`.
"""

import ast
from collections.abc import Callable, Collection, Iterator, Mapping

from renderer.builders.secret_bindings import CONSTRUCTORS, NEW, Bindings, binds
from renderer.builders.secret_imports import imported_path, imports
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
    "run_builder",
}
_PACKAGES = ("renderer.builders.", "renderer.template_filters.")
_SETTERS = ("add_", "register", "set_")
# Each builtin returns a new container, never what it was handed.
_CONTAINERS = CONSTRUCTORS | {"tuple", "frozenset", "sorted"}
# Each expression builds a new object, or a value no change reaches.
_BUILT = (
    *NEW,
    ast.Tuple,
    ast.GeneratorExp,
    ast.Constant,
    ast.JoinedStr,
    ast.Lambda,
    ast.Compare,
)


class _Sharing:
    """Which values of a role's builder may be, or may hold, an object the renderer shares.

    Every value an import reaches is shared, and no builtin name is. Sharing then flows to a
    name from each of its bindings and each store into it, to a function's call from its
    returns, and to a parameter from what each call hands it. A parameter of an entry or of
    a plain function only ever called by name carries what it is handed. Every other
    parameter, the name an `except` binds, and the result of a call of anything
    but a function the module defines, a library function and a builtin, is shared.

    `holds` answers whether a value may be or hold such an object, and `is_shared` whether
    it may be one itself. A display the builder writes holds what it is built from, and a
    store into a name makes the name hold the value, but neither makes it shared: an item
    or an attribute read from it is. A function's name is matched in the scope that binds
    it, so a local variable of the same name elsewhere leaves it alone.
    """

    def __init__(self, bindings: Bindings, entries: Collection[str]) -> None:
        self.bindings = bindings
        self.entries = entries
        tree = bindings.tree
        self.imports = imports(tree)
        self.sources: dict[tuple[ast.AST, str], list[ast.AST | None]] = {}
        # Each binding's source again, with whether the name takes the whole value rather
        # than an item of it, as an iteration or an unpacking target does.
        self.origins: dict[tuple[ast.AST, str], list[tuple[ast.AST | None, bool]]] = {}
        self.calls: dict[tuple[ast.AST, str], list[ast.Call]] = {}
        self.returns: dict[ast.AST, list[ast.expr]] = {}
        nodes = list(ast.walk(tree))
        callees = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
        self.valued = {
            bindings.binder(n)
            for n in nodes
            if isinstance(n, ast.Name) and id(n) not in callees
        }
        for node in nodes:
            for name, source, whole in _sources(node, bindings.parent):
                key = (bindings.scope[node], name)
                self.sources.setdefault(key, []).append(source)
                self.origins.setdefault(key, []).append((source, whole))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                called = bindings.binder(node.func)
                if called is not None:
                    self.calls.setdefault(called, []).append(node)
            if isinstance(node, ast.Return) and node.value is not None:
                self.returns.setdefault(bindings.scope[node], []).append(node.value)
        for node in nodes:
            for target, values in _fills(node, _changes):
                root = _root(target)
                key = isinstance(root, ast.Name) and bindings.binder(root)
                if key:
                    self.sources[key].extend(values)
        # A name or a function shares once any source does, and none ever stops.
        self.shared: set[object] = set()
        while risen := self._risen():
            self.shared |= risen
        self.being: set[object] = set()
        while risen := self._risen_being():
            self.being |= risen

    def _risen(self) -> set[object]:
        names: set[object] = {
            key
            for key, sources in self.sources.items()
            if key not in self.shared and any(map(self._source, sources))
        }
        functions = {
            function
            for function, values in self.returns.items()
            if function not in self.shared and any(map(self.holds, values))
        }
        return names | functions

    def _risen_being(self) -> set[object]:
        names: set[object] = {
            key
            for key, origins in self.origins.items()
            if key not in self.being and any(self._origin(*o) for o in origins)
        }
        functions = {
            function
            for function, values in self.returns.items()
            if function not in self.being and any(map(self.is_shared, values))
        }
        return names | functions

    def changes(self, node: ast.AST) -> bool:
        """Whether `node` may change in place an object the builder did not build.

        A call that changes a name each of whose bindings is a new display changes only
        that object, so what it hands the call is not judged.
        """
        if isinstance(node, ast.Subscript) and isinstance(
            node.ctx, ast.Store | ast.Del
        ):
            return self.is_shared(node.value)
        if isinstance(node, ast.AugAssign):
            return self.is_shared(node.target)
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            return False
        if not _changes(node.func.attr):
            return False
        receiver = node.func.value
        if self.is_shared(receiver):
            return True
        return not self.bindings.is_new(receiver) and any(
            map(self.is_shared, node.args)
        )

    def holds(self, node: ast.expr) -> bool:
        """Whether `node` may be, or may hold, an object the renderer shares."""
        if isinstance(node, ast.Constant | ast.JoinedStr | ast.Lambda):
            return False
        if isinstance(node, ast.Name):
            return self._name(node, self.shared)
        if isinstance(
            node, ast.Attribute | ast.Subscript | ast.Starred | ast.NamedExpr
        ):
            return self.holds(node.value)
        if isinstance(node, ast.Call):
            return self._call(node)
        return any(map(self.holds, _parts(node)))

    def is_shared(self, node: ast.expr) -> bool:
        """Whether `node` may itself be an object the renderer shares."""
        if isinstance(node, ast.Name):
            return self._name(node, self.being)
        if isinstance(node, ast.Attribute | ast.Subscript | ast.Starred):
            return self.holds(node.value)
        if isinstance(node, ast.NamedExpr):
            return self.is_shared(node.value)
        if isinstance(node, ast.Call):
            return self._call_is(node)
        if isinstance(node, ast.BoolOp):
            return any(map(self.is_shared, node.values))
        if isinstance(node, ast.IfExp):
            return self.is_shared(node.body) or self.is_shared(node.orelse)
        if isinstance(node, _BUILT):
            return False
        return self.holds(node)

    def _name(self, name: ast.Name, keys: set[object]) -> bool:
        if name.id in self.bindings.declared:
            return any(key[1] == name.id for key in keys if isinstance(key, tuple))
        key = self.bindings.binder(name)
        return key in keys

    def _call(self, call: ast.Call) -> bool:
        if any(map(self.holds, call_arguments(call))):
            return True
        function = call.func
        if self._library_function(function):
            return False
        if isinstance(function, ast.Attribute):
            return self.holds(function.value)
        if not isinstance(function, ast.Name):
            return True
        key = self.bindings.binder(function)
        if key is None:
            return False
        defined = self.sources[key]
        if all(isinstance(d, ast.FunctionDef | ast.AsyncFunctionDef) for d in defined):
            return any(d in self.shared for d in defined)
        return True

    def _call_is(self, call: ast.Call) -> bool:
        """Whether what `call` returns may itself be an object the renderer shares.

        A library function or a builtin may return what it was handed, other than a
        constructor of a new container, and a method may return its object or a part of it.
        """
        handed = any(map(self.holds, call_arguments(call)))
        function = call.func
        if self._library_function(function):
            return handed
        if isinstance(function, ast.Attribute):
            return handed or self.holds(function.value)
        if not isinstance(function, ast.Name):
            return True
        key = self.bindings.binder(function)
        if key is None:
            return handed and function.id not in _CONTAINERS
        defined = self.sources[key]
        if all(isinstance(d, ast.FunctionDef | ast.AsyncFunctionDef) for d in defined):
            return any(d in self.being for d in defined)
        return True

    def _library_function(self, function: ast.expr) -> bool:
        """Whether `function` is a public function of a module a builder may import.

        Its root name must read an import's binding, so a parameter or a local that
        shadows the import is not taken for the library.
        """
        root = function
        while isinstance(root, ast.Attribute):
            root = root.value
        key = isinstance(root, ast.Name) and self.bindings.binder(root)
        if not key or not all(isinstance(s, ast.alias) for s in self.sources[key]):
            return False
        path = imported_path(function, self.imports) or ""
        module, _, name = path.rpartition(".")
        public = name.isidentifier() and not name.startswith("_")
        return public and owns_results(module)

    def _source(self, source: ast.AST | None) -> bool:
        if isinstance(source, ast.expr):
            return self.holds(source)
        if isinstance(source, ast.arg):
            return self._parameter(source, self.holds)
        named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        return not isinstance(source, named)

    def _origin(self, source: ast.AST | None, whole: bool) -> bool:
        if isinstance(source, ast.expr):
            return self.is_shared(source) if whole else self.holds(source)
        if isinstance(source, ast.arg):
            return self._parameter(source, self.is_shared)
        return self._source(source)

    def _parameter(self, parameter: ast.arg, judge: Callable[[ast.expr], bool]) -> bool:
        function = self.bindings.scope[parameter]
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            return True
        outer = self.bindings.parent[function]
        if function.name in self.entries and outer is self.bindings.tree:
            return False
        closed = not function.decorator_list and not isinstance(outer, ast.ClassDef)
        key = (self.bindings.scope[function], function.name)
        if not closed or key in self.valued:
            return True
        arguments = function.args
        defaults = [*arguments.defaults, *filter(None, arguments.kw_defaults)]
        handed = [a for c in self.calls.get(key, []) for a in call_arguments(c)]
        return any(map(judge, [*handed, *defaults]))


def owns_results(module: str) -> bool:
    """Whether a builder owns what a public function of `module` returns, as a new object.

    That holds while no such function returns, embeds or defaults to an object its module
    keeps, which `test_builder_secret_state_library.py` holds each such module to.
    """
    within = [module.removeprefix(p) for p in _PACKAGES if module.startswith(p)]
    flat = bool(within) and "." not in within[0] and _allowed(module)
    return flat or module in STDLIB | LIBRARY


def shared_changes(bindings: Bindings, entries: Collection[str]) -> Iterator[str]:
    """Each change in a role's builder to what the renderer shares, as `line N: what`.

    Args:
        bindings: The builder's bindings.
        entries: The functions the renderer calls, whose parameters it hands nothing shared.
    """
    parent = bindings.parent
    sharing = _Sharing(bindings, entries)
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
        if sharing.changes(node):
            yield f"line {node.lineno}: a builder changes no object it did not build"
        if _names_a_changer(node, parent.get(node)):
            yield (
                f"line {node.lineno}: a builder calls a method that changes its object "
                "only where it names the object"
            )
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
        for filled, values in _fills(node, FILLERS.__contains__):
            if any(tracked(kind(v)) for v in values) and not bindings.is_new(filled):
                yield (
                    f"line {filled.lineno}: a secret fills what the check cannot follow; "
                    "fill a name bound to a new display"
                )


def _sources(
    node: ast.AST, parent: Mapping[ast.AST, ast.AST]
) -> list[tuple[str, ast.AST | None, bool]]:
    """Each name `node` binds, with what it binds it from, and whether it takes all of it.

    The source is None for an unknown value. A name a target unpacks is bound from the whole
    value, an iteration target from what it iterates, a `with` target from its context, and
    a `match` capture from the subject. Only a plain assignment or a walrus takes the whole
    value; each other name takes an item or a part of it.
    """
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        holder = parent[node]
        unpacked = False
        while isinstance(holder, ast.Tuple | ast.List | ast.Starred):
            holder = parent[holder]
            unpacked = True
        if isinstance(holder, ast.AugAssign):
            return []
        if isinstance(holder, ast.Assign | ast.AnnAssign | ast.NamedExpr):
            if holder.value is None:
                return []
            return [(node.id, holder.value, not unpacked)]
        if isinstance(holder, ast.For | ast.AsyncFor | ast.comprehension):
            return [(node.id, holder.iter, False)]
        if isinstance(holder, ast.withitem):
            return [(node.id, holder.context_expr, False)]
        return [(node.id, None, True)]
    named = (ast.arg, ast.alias, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    if isinstance(node, named):
        return [(name, node, True) for name, _ in binds(node, parent)]
    match = node
    while isinstance(match, ast.pattern | ast.match_case):
        match = parent[match]
    subject = match.subject if isinstance(match, ast.Match) else None
    return [(name, subject, False) for name, _ in binds(node, parent)]


def _root(target: ast.expr) -> ast.expr:
    while isinstance(target, ast.Attribute | ast.Subscript):
        target = target.value
    return target


def _parts(node: ast.AST) -> list[ast.expr]:
    """The values `node` is built from: its expressions, and what each `for` of it iterates."""
    parts = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.comprehension):
            parts += [child.iter, *child.ifs]
        elif isinstance(child, ast.expr):
            parts.append(child)
    return parts


def _changes(method: str) -> bool:
    """Whether a call of `method` may change the object it is called on."""
    return method in MUTATORS or method.startswith(_SETTERS) or _is_dunder(method)


def _fills(
    node: ast.AST, fills: Callable[[str], bool]
) -> list[tuple[ast.expr, list[ast.expr]]]:
    """What `node` fills, each with the values it fills it with.

    Args:
        node: Any node of a module.
        fills: Whether a call of a method of that name fills the object it is called on.
    """
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        filled = fills(node.func.attr)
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


def _names_a_changer(node: ast.AST, parent: ast.AST | None) -> bool:
    """Whether `node` reaches a method that changes its object other than to call it there.

    That is such a method passed or bound as a value, as `u = table.update` and
    `map(dict.update, ...)` bind one, and one named to `getattr` or its kin.
    """
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
        called = isinstance(parent, ast.Call) and parent.func is node
        return not called and _changes(node.attr)
    return _changes(_named(node, parent))


def _importable(node: ast.Import | ast.ImportFrom) -> bool:
    if isinstance(node, ast.Import):
        return all(alias.name in STDLIB for alias in node.names)
    module = node.module or ""
    if node.level or _allowed(module):
        return True
    return all(_allowed(f"{module}.{alias.name}") for alias in node.names)


def _allowed(module: str) -> bool:
    if module == "renderer.builders.isolation":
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
