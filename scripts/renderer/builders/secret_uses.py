"""The static check on a builder's source: a secret sits only where it ships unchanged.

`SecretRef` gives its value to a bare f-string field and to nothing else, so the type holds a
secret wherever the value travels. Once an f-string has written the value into text, that
text is a plain `str`, and any transform of it ships a value the secret never had.
`refused_uses` reads a module's syntax tree for that half.

The check is an allow-list. It tracks:

- a secret: a subscript or `.get()` whose key is a literal secret key, an f-string that
  interpolates one, the text `payload` renders, and what a library shape returns when it
  was handed one;
- a holder: a dict, list, tuple or set display, or a comprehension, that holds a secret;
- a parameter, which may be handed a secret, and the text an f-string writes one into.
  A literal key that names no secret reads nothing from a parameter, as `ctx["port"]` does;
- in a role's builder, a value built from a parameter, as `dict(ctx)`, `{**ctx}` and the
  loop variable of `ctx.values()` are. Any key may read a secret from it, so it carries
  what a parameter does. A library module is checked with every parameter standing for a
  secret, so the check follows no copy there.
  In a role's builder only `manifests` is called from outside, so a parameter of any other
  plain function that is only ever called by name carries what its call sites hand it and
  its defaults give it, and nothing more. A library function, a method, a lambda, a
  decorated function and a function named as a value keep the rule: the check cannot read
  every call.

It follows each through the names it is bound to, through the items and the iteration of a
holder, and into the parameters and out of the returns of the module's own functions. A
secret may then sit in a bare f-string field, as a dict value, as an element, on the right
of an assignment to a name or an item, in the `return` of a function that is called by
name, and as an argument to a library shape, to a function of the module or to a call that
fills a holder. A holder may also be indexed, iterated and
asked for its items. Text a parameter was written into may be the key a subscript reads,
as in `ctx[f"app_{component}_limit"]`, and text a known secret was written into may not.
Every other position is refused: an operand, a slice, a method, a
comparison, a test, an error's message, and an argument to anything else. So is each way
out of a function that the check cannot follow to its reader: a `yield`, a method's
`return`, an attribute, a class body's name, and a function passed or bound as a value. `format()`,
`.format()`, `.format_map()` and `.vformat()` are refused when the text or a value they take
carries anything the check tracks, because they interpolate where the check cannot read. So
is `%` on text. A call whose text and values carry nothing, as in
`SCRIPT.format(uid=ctx["puid"])`, is allowed in a role's builder, and every formatter call is
refused in a library module. A formatter bound or passed as a value, or named by a string as
`getattr(s, "format")` names one, is refused everywhere.

A library shape is a name imported from `renderer.builders`. The check does not follow text
into one: a library module is checked on its own, where the secret is a parameter. So the
bound of the check is a library function that transforms a string it was handed with a
secret already written into it, without an f-string of its own. `SecretRef` covers the
function handed the secret itself, and a key that is no literal.

`renderer.builders.role.render` runs the check on a role's builder before the builder runs.
"""

import ast
from collections.abc import Collection, Iterable, Iterator

from renderer.builders.secret_kinds import (
    Kind,
    position,
    raise_kind,
    text_kind,
    tracked,
)

LIBRARY = "renderer.builders"
# Its text holds each secret its template names.
PAYLOAD = "payload"
_FORMATTERS = {"format", "format_map", "vformat", "__format__"}
_FILLERS = {"append", "extend", "insert", "add", "update", "setdefault"}
_HOLDER_METHODS = _FILLERS | {"items", "values", "keys", "get", "pop", "copy"}
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
_DISPLAYS = (ast.List, ast.Tuple, ast.Set)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.GeneratorExp)
_CARRIERS = (
    ast.Name,
    ast.Subscript,
    ast.JoinedStr,
    ast.Dict,
    ast.DictComp,
    ast.IfExp,
    ast.Starred,
    ast.NamedExpr,
    *_DISPLAYS,
    *_COMPREHENSIONS,
)


def refused_uses(
    tree: ast.Module, keys: Collection[str], entry: str | None = None
) -> list[str]:
    """Each use in `tree` that could ship a secret changed, as `line N: what`.

    Args:
        tree: A builder module's syntax tree.
        keys: The secret key names.
        entry: The one function of a role's builder that is called from outside it. None
            for a library module, whose every function is.
    """
    return sorted(set(_Module(tree, frozenset(keys), entry).refusals()))


class _Module:
    """One module's tracked values: what each name, parameter and return carries."""

    def __init__(
        self, tree: ast.Module, keys: frozenset[str], entry: str | None
    ) -> None:
        self.tree = tree
        self.keys = keys
        self.entry = entry
        # A role's builder holds `ctx` itself, so a copy of it may hand a secret on. A
        # library module is checked with every parameter standing for a secret instead.
        self.follows_copies = entry is not None
        nodes = list(ast.walk(tree))
        callees = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
        # A function named anywhere but as the callee of a call may be called from anywhere.
        self.valued = {
            n.id for n in nodes if isinstance(n, ast.Name) and id(n) not in callees
        }
        self.parent: dict[ast.AST, ast.AST] = {}
        self.scope: dict[ast.AST, ast.AST] = {}
        self.names: dict[ast.AST, dict[str, Kind | None]] = {tree: {}}
        self.declared_outer: dict[ast.AST, set[str]] = {}
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        self.returns: dict[str, Kind | None] = {}
        self.shapes = set(_library_names(tree))
        self._index(tree, tree)
        # A name can be bound from one bound later in the text, and a parameter from a call
        # below its function, so bind until nothing rises.
        while any([self._bind(node) for node in nodes]):
            pass

    def _index(self, node: ast.AST, scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.parent[child] = node
            self.scope[child] = scope
            if isinstance(child, ast.Global | ast.Nonlocal):
                self.declared_outer.setdefault(scope, set()).update(child.names)
            if not isinstance(child, _SCOPES):
                self._index(child, scope)
                continue
            arguments = child.args
            parameters = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
            ]
            parameters += [a for a in (arguments.vararg, arguments.kwarg) if a]
            handed = None if self._is_closed(child, node) else Kind.PARAMETER
            self.names[child] = {a.arg: handed for a in parameters}
            if not isinstance(child, ast.Lambda):
                self.functions.setdefault(child.name, []).append(child)
            self._index(child, child)
            # A default is evaluated where the function is defined.
            for default in _defaults(arguments):
                self.scope[default] = scope
                self._index(default, scope)

    def _is_closed(self, function: ast.AST, holder: ast.AST) -> bool:
        """Whether every call of `function` is one the check reads, so it binds each parameter.

        That holds in a role's builder for a plain function that is only ever called by
        name. Such a parameter carries what a call site hands it and nothing more.
        """
        return (
            self.entry is not None
            and isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
            and function.name != self.entry
            and function.name not in self.valued
            and not function.decorator_list
            and not isinstance(holder, ast.ClassDef)
        )

    def _enclosing(self, scope: ast.AST) -> Iterator[ast.AST]:
        """`scope`, then each scope around it, out to the module."""
        while scope is not self.tree:
            yield scope
            scope = self.scope[scope]
        yield scope

    def _lookup(self, name: ast.Name) -> Kind | None:
        for scope in self._enclosing(self.scope[name]):
            if name.id in self.names[scope]:
                return self.names[scope][name.id]
        return None

    def _raise_name(
        self, name: ast.Name, kind: Kind | None, outward: bool = False
    ) -> bool:
        """Bind `name` in its scope, and in each scope around it for a name it shares.

        Args:
            name: The name bound.
            kind: What it carries.
            outward: The bind fills what the name already holds, so the name may be an
                enclosing function's.
        """
        scope = self.scope[name]
        if not outward and name.id not in self.declared_outer.get(scope, ()):
            return raise_kind(self.names[scope], name.id, kind)
        outer = [
            raise_kind(self.names[s], name.id, kind) for s in self._enclosing(scope)
        ]
        return any(outer)

    def _bind(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Assign):
            return any([self._bind_target(t, node.value) for t in node.targets])
        if isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
            return self._bind_target(node.target, node.value)
        if isinstance(node, ast.AugAssign):
            return self._bind_root(node.target, self.kind(node.value))
        if isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            return self._bind_items(node.target, self.kind(node.iter))
        if isinstance(node, ast.Call):
            return self._bind_call(node)
        if isinstance(node, _SCOPES):
            return self._bind_defaults(node)
        function = self.scope.get(node)
        if (
            isinstance(node, ast.Return)
            and node.value is not None
            and isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        ):
            kind = self.kind(node.value)
            followed = tracked(kind) or self.follows_copies
            return followed and raise_kind(self.returns, function.name, kind)
        return False

    def _bind_target(self, target: ast.expr, value: ast.expr) -> bool:
        if isinstance(target, ast.Name):
            return self._raise_name(target, self.kind(value))
        if not isinstance(target, ast.Tuple | ast.List):
            return self._bind_root(target, self.kind(value))
        if isinstance(value, ast.Tuple | ast.List) and len(value.elts) == len(
            target.elts
        ):
            pairs = zip(target.elts, value.elts, strict=True)
            return any([self._bind_target(t, v) for t, v in pairs])
        return self._bind_items(target, self.kind(value))

    def _bind_items(self, target: ast.expr, kind: Kind | None) -> bool:
        """Bind each name in `target` to what an item of a value of `kind` carries."""
        held = self._holder([kind])
        if held is None:
            return False
        item = Kind.SECRET if tracked(held) else Kind.DERIVED
        names = [n for n in ast.walk(target) if isinstance(n, ast.Name)]
        return any([self._raise_name(n, item) for n in names])

    def _bind_root(self, target: ast.expr, kind: Kind | None) -> bool:
        """Bind the name `target` is stored into or under: `d` for `d[k] = v` and `d |= v`."""
        root = target
        while isinstance(root, ast.Subscript | ast.Attribute):
            root = root.value
        if not isinstance(root, ast.Name) or self._holder([kind]) is None:
            return False
        if not tracked(kind):
            stored = Kind.DERIVED
        else:
            stored = kind if root is target else Kind.HOLDER
        return self._raise_name(root, stored, outward=True)

    def _bind_defaults(
        self, function: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
    ) -> bool:
        arguments = function.args
        positional = [*arguments.posonlyargs, *arguments.args]
        pairs = [
            *zip(reversed(positional), reversed(arguments.defaults), strict=False),
            *zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True),
        ]
        names = self.names[function]
        return any(
            [
                raise_kind(names, p.arg, self.kind(default))
                for p, default in pairs
                if default
            ]
        )

    def _bind_call(self, call: ast.Call) -> bool:
        function = call.func
        if isinstance(function, ast.Attribute) and function.attr in _FILLERS:
            filled = self._holder(self.kind(a) for a in _arguments(call))
            return self._bind_root(function.value, filled)
        if not isinstance(function, ast.Name):
            return False
        risen = False
        for definition in self.functions.get(function.id, []):
            names = self.names[definition]
            spread = [k.value for k in call.keywords if k.arg is None]
            spread += [a for a in call.args if isinstance(a, ast.Starred)]
            # No telling which parameter takes it.
            spread_kind = self._holder(self.kind(a) for a in spread)
            if spread_kind is not None:
                handed = Kind.SECRET if tracked(spread_kind) else Kind.DERIVED
                risen |= any([raise_kind(names, name, handed) for name in names])
            arguments = definition.args
            positional = [*arguments.posonlyargs, *arguments.args]
            for parameter, value in zip(positional, call.args, strict=False):
                if isinstance(value, ast.Starred):
                    break
                risen |= raise_kind(names, parameter.arg, self.kind(value))
            for keyword in call.keywords:
                if keyword.arg in names:
                    risen |= raise_kind(names, keyword.arg, self.kind(keyword.value))
        return risen

    def kind(self, node: ast.expr) -> Kind | None:
        """What `node` carries, or None for a value the check does not track."""
        if isinstance(node, ast.Name):
            return self._lookup(node)
        if isinstance(node, ast.Starred | ast.NamedExpr):
            return self.kind(node.value)
        if isinstance(node, ast.IfExp):
            kinds = [k for k in map(self.kind, (node.body, node.orelse)) if k]
            return max(kinds, default=None)
        if isinstance(node, ast.JoinedStr):
            fields = [v for v in node.values if isinstance(v, ast.FormattedValue)]
            return text_kind((self.kind(f.value) for f in fields), Kind.PARAMETER)
        if isinstance(node, ast.Dict):
            return self._holder(self.kind(v) for v in node.values)
        if isinstance(node, _DISPLAYS):
            return self._holder(self.kind(e) for e in node.elts)
        if isinstance(node, _COMPREHENSIONS):
            return self._holder([self.kind(node.elt)])
        if isinstance(node, ast.DictComp) and node.value is not None:
            return self._holder([self.kind(node.value)])
        if isinstance(node, ast.Subscript):
            base = self.kind(node.value)
            if base is Kind.HOLDER or self._names_a_key(node.slice):
                return Kind.SECRET
            if base is Kind.PARAMETER:
                literal = isinstance(node.slice, ast.Constant)
                return None if literal else Kind.PARAMETER
        if isinstance(node, ast.Call) and self._is_modelled(node):
            return self._call_kind(node)
        if isinstance(node, ast.Call) and self._reads_a_plain_key(node):
            return self._derived(self.kind(a) for a in _arguments(node)[1:])
        # Any other expression built on a secret is one, so a name bound to it stays tracked,
        # and one built on a parameter may hold a secret, as `dict(ctx)` does.
        children = (
            [node.func, *_arguments(node)]
            if isinstance(node, ast.Call)
            else [c for c in ast.iter_child_nodes(node) if isinstance(c, ast.expr)]
        )
        return self._derived(self.kind(c) for c in children)

    def _names_a_key(self, node: ast.expr) -> bool:
        return (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in self.keys
        )

    def _holder(self, kinds: Iterable[Kind | None]) -> Kind | None:
        """What a holder of values of `kinds` carries."""
        carried = [k for k in kinds if k is not None]
        if any(tracked(k) for k in carried):
            return Kind.HOLDER
        return Kind.DERIVED if carried and self.follows_copies else None

    def _derived(self, kinds: Iterable[Kind | None]) -> Kind | None:
        """What an expression built from values of `kinds` carries."""
        carried = [k for k in kinds if k is not None]
        built = text_kind(carried, Kind.HOLDER)
        return built or (Kind.DERIVED if carried and self.follows_copies else None)

    def _reads_a_plain_key(self, call: ast.Call) -> bool:
        """Whether `call` is `.get()` of a parameter with a literal key that names no secret."""
        function = call.func
        return (
            isinstance(function, ast.Attribute)
            and function.attr == "get"
            and self.kind(function.value) is Kind.PARAMETER
            and bool(call.args)
            and isinstance(call.args[0], ast.Constant)
        )

    def _is_local(self, function: ast.expr) -> bool:
        return isinstance(function, ast.Name) and function.id in self.functions

    def _is_shape(self, function: ast.expr) -> bool:
        root = function
        while isinstance(root, ast.Attribute):
            root = root.value
        return isinstance(root, ast.Name) and root.id in self.shapes

    def _is_modelled(self, call: ast.Call) -> bool:
        """Whether the check knows what `call` returns, and so reads it where it stands."""
        function = call.func
        if self._is_local(function) or self._is_shape(function):
            return True
        if not isinstance(function, ast.Attribute):
            return False
        reads_a_key = bool(call.args) and self._names_a_key(call.args[0])
        return self.kind(function.value) is Kind.HOLDER or (
            function.attr == "get" and reads_a_key
        )

    def _call_kind(self, call: ast.Call) -> Kind | None:
        """What a modelled call returns."""
        function = call.func
        if isinstance(function, ast.Name) and function.id in self.functions:
            return self.returns.get(function.id)
        if self._is_shape(function) and _callee(function) != PAYLOAD:
            # A shape can return text, so what it returns is no holder to index.
            return text_kind((self.kind(a) for a in _arguments(call)), Kind.HOLDER)
        return Kind.SECRET

    def refusals(self) -> Iterator[str]:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call) and self._formats_a_carrier(node):
                yield (
                    f"line {node.lineno}: {ast.unparse(node.func)}() interpolates "
                    "where the check cannot read; write an f-string"
                )
            if isinstance(node, ast.expr) and self._names_a_formatter(node):
                yield (
                    f"line {node.lineno}: a formatter is passed or bound as a value, "
                    "where the check cannot read what it is called with"
                )
            if isinstance(node, ast.expr) and self._formats_with_percent(node):
                yield (
                    f"line {node.lineno}: % interpolates a parameter's value where "
                    "the check cannot read; write an f-string"
                )
            if isinstance(node, ast.Name) and self._escapes(node):
                yield (
                    f"line {node.lineno}: a function that returns a secret is passed or "
                    "bound, where the check cannot follow its call"
                )
            # An expression built on a secret holds the refused use one level down, so
            # judging it too would report one mistake once per level.
            if not isinstance(node, _CARRIERS) and not (
                isinstance(node, ast.Call) and self._is_modelled(node)
            ):
                continue
            if isinstance(getattr(node, "ctx", None), ast.Store | ast.Del):
                continue
            kind = self.kind(node)
            if kind is not None and tracked(kind) and not self._allowed(node, kind):
                yield f"line {node.lineno}: {position(self.parent[node])}"

    def _formats_a_carrier(self, call: ast.Call) -> bool:
        """Whether `call` is a formatter that a secret, a holder or a parameter could reach.

        In a library module, where the check does not follow copies, that is every one.
        """
        function = call.func
        if _callee(function) not in _FORMATTERS:
            return False
        if not self.follows_copies:
            return True
        text = [function.value] if isinstance(function, ast.Attribute) else []
        return any(self.kind(v) is not None for v in [*text, *_arguments(call)])

    def _names_a_formatter(self, node: ast.AST) -> bool:
        """Whether `node` reaches a formatter other than by calling it where it is named.

        That covers `s.format` and `format` bound or passed as a value, and a formatter named
        by a string, as `getattr(s, "format")` names one.
        """
        parent = self.parent.get(node)
        called = isinstance(parent, ast.Call) and parent.func is node
        if isinstance(node, ast.Attribute):
            return node.attr in _FORMATTERS and not called
        if isinstance(node, ast.Name):
            loaded = isinstance(node.ctx, ast.Load)
            return node.id in _FORMATTERS and loaded and not called
        if isinstance(node, ast.Constant):
            passed = isinstance(parent, ast.Call | ast.keyword)
            return node.value in _FORMATTERS and passed
        return False

    def _formats_with_percent(self, node: ast.AST) -> bool:
        """Whether `node` is `"text" % values` whose values a parameter built.

        A tracked operand is refused as one, so this reports only the untracked rest.
        """
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)):
            return False
        text = isinstance(node.left, ast.JoinedStr) or (
            isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
        )
        kind = self.kind(node.right)
        return text and kind is not None and not tracked(kind)

    def _allowed(self, node: ast.expr, kind: Kind) -> bool:
        parent = self.parent[node]
        holder = kind is Kind.HOLDER
        if isinstance(parent, ast.Assign | ast.AnnAssign):
            return node is parent.value and self._is_followed(parent)
        if isinstance(parent, ast.Return):
            return self._is_followed(parent)
        if isinstance(parent, ast.NamedExpr | ast.Expr | ast.Starred):
            return True
        if isinstance(parent, _DISPLAYS):
            return True
        if isinstance(parent, ast.Dict):
            return any(node is value for value in parent.values)
        if isinstance(parent, ast.IfExp):
            return node is not parent.test
        if isinstance(parent, _COMPREHENSIONS):
            return node is parent.elt
        if isinstance(parent, ast.DictComp):
            return node is parent.value
        if isinstance(parent, ast.FormattedValue):
            return not holder and parent.conversion == -1 and parent.format_spec is None
        if isinstance(parent, ast.keyword):
            return self._takes(self.parent[parent], kind)
        if isinstance(parent, ast.Call):
            return node is not parent.func and self._takes(parent, kind)
        if isinstance(parent, ast.Subscript) and node is parent.slice:
            # A key picks a value and ships nowhere, and a miss names it in a KeyError.
            return kind is Kind.WRITTEN
        if isinstance(parent, ast.AugAssign | ast.Subscript):
            return holder and node is parent.value
        if isinstance(parent, ast.For | ast.AsyncFor | ast.comprehension):
            return holder and node is parent.iter
        if isinstance(parent, ast.Attribute):
            if isinstance(parent.ctx, ast.Store):
                # The assignment that stores on it is the one refused.
                return holder
            call = self.parent[parent]
            asked = isinstance(call, ast.Call) and call.func is parent
            return holder and asked and parent.attr in _HOLDER_METHODS
        return False

    def _is_followed(self, statement: ast.Assign | ast.AnnAssign | ast.Return) -> bool:
        """Whether the check can follow what `statement` binds or returns to where it is read.

        It follows a name, an item, and the return of a function that is called by name. It
        does not follow an attribute, a class body's name or a method's return, which are
        read through an object.
        """
        if isinstance(statement, ast.Return):
            function = self.scope[statement]
            return not isinstance(function, ast.Lambda) and not isinstance(
                self.parent.get(function), ast.ClassDef
            )
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )
        on_an_object = any(isinstance(t, ast.Attribute) for t in targets)
        return not on_an_object and not isinstance(self.parent[statement], ast.ClassDef)

    def _escapes(self, node: ast.Name) -> bool:
        """Whether `node` names a function that returns a secret without calling it.

        A function passed or bound as a value is called where the check cannot tell.
        """
        if not isinstance(node.ctx, ast.Load):
            return False
        parent = self.parent[node]
        called = isinstance(parent, ast.Call) and parent.func is node
        returns = tracked(self.returns.get(node.id))
        shadowed = any(
            node.id in self.names[s] for s in self._enclosing(self.scope[node])
        )
        return returns and not called and not shadowed

    def _takes(self, call: ast.AST, kind: Kind) -> bool:
        """Whether `call` is one a value of `kind` may be an argument of."""
        if not isinstance(call, ast.Call):
            return False
        function = call.func
        if self._is_local(function) or self._is_shape(function):
            return True
        if isinstance(function, ast.Attribute) and function.attr in _FILLERS:
            return True
        # `refusals` reports a formatter once, for the call itself.
        if _callee(function) in _FORMATTERS:
            return True
        # An error may name a parameter. It may not name what the module knows is a secret,
        # because a failed render prints the error.
        raised = self.parent[call]
        in_an_error = isinstance(raised, ast.Raise) and raised.exc is call
        return kind is Kind.WRITTEN and in_an_error


def _library_names(tree: ast.Module) -> Iterator[str]:
    """Each name `tree` binds by importing from the builder library."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(LIBRARY):
            yield from (alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            yield from (
                alias.asname
                for alias in node.names
                if alias.asname and alias.name.startswith(LIBRARY)
            )


def _defaults(arguments: ast.arguments) -> list[ast.expr]:
    return [*arguments.defaults, *(d for d in arguments.kw_defaults if d)]


def _arguments(call: ast.Call) -> list[ast.expr]:
    return [*call.args, *(keyword.value for keyword in call.keywords)]


def _callee(function: ast.expr) -> str | None:
    if isinstance(function, ast.Name):
        return function.id
    return function.attr if isinstance(function, ast.Attribute) else None
