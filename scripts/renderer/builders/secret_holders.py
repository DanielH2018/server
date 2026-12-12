"""The calls and reads of a holder that keep each item whole, for `secret_uses.refused_uses`.

A holder's kind does not tell a dict or a list of whole values from a holder of a secret's
characters, as `plain(text)` and `[*text]` are. So a call in `KEEPS_ORDER` may take any
holder, because it hands each item on unchanged and in order, as `[*held]` does. A call in
`READS_KEYS` and a truth test reorder, count or test what they read, so each takes only
a dict whose keys no secret reaches: a display or comprehension, whose keys the check
refuses to be a secret, or its `.items()` or `.keys()`, or a name bound to nothing else
that nothing can add a key to. A `str.join` on a literal separator takes a list or tuple
display with no star, whose elements it writes whole. `a | b` of holders is a new holder,
as `a |= b` fills one.

A name is sealed when it is bound once, to a dict display whose keys are literal strings,
and nothing can change it or a value in it. A literal key reads a value in place, by a `str`
method or an f-string field. The whole dict is read only for its keys or its length, as a
test, by a deep copy, or shipped. `Holders.known` then gives what a literal key reads: the
value the display put under it.

Both hold only while each read of the name sits in the function that binds it. A dict is
shipped when it leaves that function only by its `return`, through a conditional's
branches, displays, dict values and names that do nothing else, because nothing in the
function runs after the return. A fill through another name, as `alias = d` then
`alias.update(...)`, leaves `d` a value the check does not track, so no rule here reads it.
"""

import ast
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from typing import TypeGuard

from renderer.builders.secret_kinds import Kind
from renderer.builders.secret_unreadable import callee, writes_bare_fields

KEEPS_ORDER = frozenset(
    {"list", "tuple", "dict", "enumerate", "copy.copy", "copy.deepcopy"}
)
READS_KEYS = frozenset({"sorted", "len"})
_COPIES = {"items", "keys", "values", "copy"}
# Each reads only a dict's keys or length, or copies it deep.
_READS_KEYS_ONLY = {"list", "tuple", "enumerate", "sorted", "len", "copy.deepcopy"}
# No `str` method changes its receiver, and no container shares a changing method's name.
_STR_METHODS = {name for name in dir(str) if not name.startswith("_")}
_TESTS = (ast.IfExp, ast.If, ast.While)
# Each reads a dict or drops a key, and none adds one.
_KEEPS_KEYS_METHODS = {"items", "keys", "values", "get", "copy", "pop"}
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.Module)


class Holders:
    """What a module's builtin calls reach, and which of its names hold a known dict."""

    def __init__(
        self,
        tree: ast.Module,
        parent: Mapping[ast.AST, ast.AST],
        imports: Mapping[str, str],
        kind_of: Callable[[ast.expr], Kind | None],
    ) -> None:
        """Read `tree` once.

        Args:
            tree: A builder module's syntax tree.
            parent: The node that holds each node of `tree`.
            imports: Each name `tree` binds by an import, mapped to the path it names.
            kind_of: What an expression carries.
        """
        self.parent = parent
        self.imports = imports
        self.kind_of = kind_of
        self.bound = _bindings(tree)
        self.loads: dict[str, list[ast.Name]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                self.loads.setdefault(node.id, []).append(node)
        assigned = [
            (n.targets[0].id, n.value, self._function_of(n))
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign)
            and len(n.targets) == 1
            and isinstance(n.targets[0], ast.Name)
            and isinstance(n.value, ast.Dict | ast.DictComp)
            and None not in getattr(n.value, "keys", [])
        ]
        displays = Counter(name for name, _, _ in assigned)
        scopes: dict[str, set[ast.AST]] = {}
        for name, _, scope in assigned:
            scopes.setdefault(name, set()).add(scope)
        self.mappings = {
            name
            for name, _, scope in assigned
            if displays[name] == self.bound[name]
            and len(scopes[name]) == 1
            and self._loaded_only(name, scope, self._keeps_keys)
        }
        self.sealed = {
            name: value
            for name, value, scope in assigned
            if isinstance(value, ast.Dict)
            and self.bound[name] == 1
            and all(map(_literal, value.keys))
            and self._loaded_only(name, scope, self._reads_whole)
        }

    def knows(self, node: ast.expr) -> bool:
        """Whether this module tells what `node` gives.

        That is a sealed name read by a literal key, `a | b` with a holder operand and no
        text, a call that hands a holder's items on whole, a holder's view or copy, and a
        format of literal-key reads that `writes_bare_fields` names.
        """
        if isinstance(node, ast.Subscript):
            return self._sealed_values(node) is not None
        if isinstance(node, ast.Call):
            return self._hands_on(node) or self._views(node) or writes_bare_fields(node)
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr)):
            return False
        kinds = [self.kind_of(node.left), self.kind_of(node.right)]
        return Kind.HOLDER in kinds and not any(k and k > Kind.HOLDER for k in kinds)

    def known(self, node: ast.expr) -> Kind | None:
        """What a node that `knows` names gives."""
        if isinstance(node, ast.Subscript):
            values = self._sealed_values(node) or []
            return max(filter(None, map(self.kind_of, values)), default=None)
        if not isinstance(node, ast.Call) or self._views(node):
            return Kind.HOLDER
        function = node.func
        if writes_bare_fields(node):
            # A key read from a value the check does not track may still give a secret.
            literal = all(isinstance(a, ast.Constant) for a in node.args)
            return None if literal else Kind.SECRET
        if isinstance(function, ast.Attribute) and function.attr == "join":
            return Kind.SECRET
        return None if self._call_path(function) == "len" else Kind.HOLDER

    def allows(self, node: ast.expr, kind: Kind) -> bool:
        """Whether a value of `kind` may sit at `node` by a rule of this module.

        A holder may be handed on whole, be the test of a dict, and be an operand of `|`.
        """
        parent = self.parent[node]
        if kind is not Kind.HOLDER:
            return False
        if isinstance(parent, ast.Call):
            return node is not parent.func and self._hands_on(parent)
        if isinstance(parent, ast.BinOp):
            return isinstance(parent.op, ast.BitOr)
        tested = isinstance(parent, _TESTS) and node is parent.test
        return tested and self._is_mapping(node)

    def _hands_on(self, call: ast.Call) -> bool:
        """Whether `call` hands on whole the items of a holder, as `list(held)` does."""
        return self._passes_on(call) and self.kind_of(call.args[0]) is Kind.HOLDER

    def _is_mapping(self, node: ast.expr) -> bool:
        """Whether `node` is a dict the module built, or a view of its keys or items."""
        if isinstance(node, ast.Dict | ast.DictComp):
            return True
        if isinstance(node, ast.Name):
            return node.id in self.mappings
        if not isinstance(node, ast.Call) or node.args:
            return False
        function = node.func
        if not isinstance(function, ast.Attribute):
            return False
        return function.attr in {"items", "keys"} and self._is_mapping(function.value)

    def _sealed_values(self, read: ast.Subscript) -> list[ast.expr] | None:
        """What `read` gives when it reads a sealed name by a literal key, else None."""
        name, key = read.value, read.slice
        if not (
            isinstance(name, ast.Name) and name.id in self.sealed and _literal(key)
        ):
            return None
        display = self.sealed[name.id]
        pairs = zip(display.keys, display.values, strict=True)
        values = [v for k, v in pairs if _literal(k) and k.value == key.value]
        return values

    def _views(self, call: ast.Call) -> bool:
        """Whether `call` asks a holder for a view or a copy, which holds its items."""
        function = call.func
        if not (isinstance(function, ast.Attribute) and function.attr in _COPIES):
            return False
        return not call.args and self.kind_of(function.value) is Kind.HOLDER

    def _call_path(self, function: ast.expr) -> str | None:
        """The builtin or imported function a call of `function` reaches, as `copy.deepcopy`.

        None when the module binds a name on the way other than by its one import, binds
        `builtins`, or star-imports, so the name may reach something else.
        """
        if isinstance(function, ast.Name):
            name = function.id
            if not (self.bound[name] or self.bound["builtins"] or self.bound["*"]):
                return name
            return self.imports.get(name) if self.bound[name] == 1 else None
        if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
            root = function.value.id
            if root in self.imports and self.bound[root] == 1:
                return f"{self.imports[root]}.{function.attr}"
        return None

    def _passes_on(self, call: ast.Call) -> bool:
        """Whether `call` hands on whole the items of its one argument, if a holder."""
        if call.keywords or len(call.args) != 1:
            return False
        handed = call.args[0]
        function = call.func
        if isinstance(function, ast.Attribute) and function.attr == "join":
            if not isinstance(handed, ast.List | ast.Tuple):
                return False
            starred = any(isinstance(e, ast.Starred) for e in handed.elts)
            return _literal(function.value) and not starred
        path = self._call_path(function)
        return path in KEEPS_ORDER or (path in READS_KEYS and self._is_mapping(handed))

    def _loaded_only(
        self, name: str, scope: ast.AST, where: Callable[[ast.Name, ast.AST], bool]
    ) -> bool:
        """Whether each read of `name` sits at a position `where` accepts, in `scope`.

        `scope` is the function that binds the name. A read in a closure could run after
        a caller changed what the function returned.
        """
        reads = self.loads.get(name, [])
        return all(self._function_of(n) is scope and where(n, scope) for n in reads)

    def _keeps_keys(self, name: ast.Name, scope: ast.AST) -> bool:
        """Whether `name` sits where nothing can add a key to the dict it holds."""
        parent = self.parent[name]
        if isinstance(parent, ast.Subscript) and parent.value is name:
            return isinstance(parent.ctx, ast.Load) or _literal(parent.slice)
        if isinstance(parent, ast.Attribute):
            call = self.parent[parent]
            asked = isinstance(call, ast.Call) and call.func is parent
            return asked and parent.attr in _KEEPS_KEYS_METHODS
        if isinstance(parent, ast.BinOp):
            return isinstance(parent.op, ast.BitOr)
        if isinstance(parent, ast.FormattedValue):
            return True
        return self._reads_keys(name, scope, KEEPS_ORDER | _READS_KEYS_ONLY)

    def _reads_whole(self, name: ast.Name, scope: ast.AST) -> bool:
        """Whether `name` sits where neither the dict it holds nor a value in it can change.

        A value is read in place, by a `str` method or an f-string field. A view of its
        values or a shallow copy would hand a value on to be changed.
        """
        parent = self.parent[name]
        if isinstance(parent, ast.Subscript) and parent.value is name:
            literal = isinstance(parent.ctx, ast.Load) and _literal(parent.slice)
            return literal and self._read_in_place(parent)
        if isinstance(parent, ast.Attribute):
            call = self.parent[parent]
            asked = isinstance(call, ast.Call) and call.func is parent
            return asked and parent.attr == "keys"
        return self._reads_keys(name, scope, _READS_KEYS_ONLY)

    def _reads_keys(
        self, name: ast.Name, scope: ast.AST, calls: Collection[str]
    ) -> bool:
        """Whether `name` is tested, handed alone to one of `calls`, or shipped."""
        parent = self.parent[name]
        if isinstance(parent, _TESTS) and parent.test is name:
            return True
        if isinstance(parent, ast.Call) and parent.args == [name]:
            return not parent.keywords and self._call_path(parent.func) in calls
        return self._shipped(name, scope, set())

    def _shipped(self, node: ast.AST, scope: ast.AST, seen: set[str]) -> bool:
        """Whether `node` leaves `scope` only by its `return`, which ends what can read it.

        It may pass through a conditional's branches, displays, dict values and names that
        do nothing else on the way.
        """
        parent = self.parent[node]
        while _carries(node, parent):
            node, parent = parent, self.parent[parent]
        if isinstance(parent, ast.Return):
            return self._function_of(parent) is scope
        if not (isinstance(parent, ast.Assign) and len(parent.targets) == 1):
            return False
        target = parent.targets[0]
        if not isinstance(target, ast.Name):
            return False
        if target.id in seen:
            return True
        reads = self.loads.get(target.id, [])
        alias = seen | {target.id}
        return all(
            self._function_of(n) is scope and self._shipped(n, scope, alias)
            for n in reads
        )

    def _function_of(self, node: ast.AST) -> ast.AST:
        """The function, class or module whose body `node` runs in."""
        node = self.parent[node]
        while not isinstance(node, _SCOPES):
            node = self.parent[node]
        return node

    def _read_in_place(self, read: ast.Subscript) -> bool:
        """Whether `read` is formatted or asked for a `str` method, which change no value."""
        parent = self.parent[read]
        if isinstance(parent, ast.FormattedValue):
            return True
        call = self.parent.get(parent)
        asked = isinstance(call, ast.Call) and call.func is parent
        return (
            asked and isinstance(parent, ast.Attribute) and parent.attr in _STR_METHODS
        )


def _carries(node: ast.AST, parent: ast.AST) -> bool:
    """Whether `parent` holds `node`'s value whole: as a branch, an element or a dict value."""
    if isinstance(parent, ast.IfExp):
        return node is not parent.test
    if isinstance(parent, ast.Dict):
        return any(node is value for value in parent.values)
    return isinstance(parent, ast.List | ast.Tuple | ast.Set)


def _bindings(tree: ast.Module) -> Counter[str]:
    """How often each name is bound or replaced in `tree`, `*` for a star import.

    An attribute stored on a name, or a name handed to `setattr` or `delattr`, counts as a
    bind of it, because it may replace what a call through the name reaches.
    """
    found: Counter[str] = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.Attribute) and not isinstance(
            node.ctx, ast.Load
        ):
            found.update(_root(node))
        elif isinstance(node, ast.arg):
            found[node.arg] += 1
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found[node.name] += 1
        elif isinstance(node, ast.alias):
            found[(node.asname or node.name).partition(".")[0]] += 1
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
            found.update([node.name] if node.name else [])
        elif isinstance(node, ast.MatchMapping):
            found.update([node.rest] if node.rest else [])
        elif isinstance(node, ast.Global | ast.Nonlocal):
            found.update(node.names)
        elif isinstance(node, ast.Call) and callee(node.func) in {"setattr", "delattr"}:
            found.update(name for a in node.args[:1] for name in _root(a))
    return found


def _root(node: ast.expr) -> list[str]:
    """The name a chain of attributes and items is read from: `a` for `a.b["c"]`."""
    while isinstance(node, ast.Attribute | ast.Subscript):
        node = node.value
    return [node.id] if isinstance(node, ast.Name) else []


def _literal(node: ast.expr | None) -> TypeGuard[ast.Constant]:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)
