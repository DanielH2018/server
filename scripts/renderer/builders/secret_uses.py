"""The static check on a builder's source: a secret sits only where it ships unchanged.

`SecretRef` gives its value to a bare f-string field and to nothing else, so the type holds a
secret wherever the value travels. Once an f-string has written the value into text, that
text is a plain `str`, and any transform of it ships a value the secret never had.
`refused_uses` reads a module's syntax tree for that half.

The check is an allow-list. It tracks:

- a secret: a subscript or `.get()` whose key is a literal secret key, an f-string that
  interpolates one, the text `payload` renders, and what a library shape returns when it
  was handed one;
- a holder: a dict, list, tuple or set display, or a comprehension, that holds a secret,
  and what `plain` or `unwrap` returns when handed one or, in a role's builder, `ctx` or a
  copy of it;
- a parameter, which may be handed a secret, and the text an f-string writes one into.
  A literal string key that names no secret reads nothing from a parameter, as
  `ctx["port"]` does. A number or a key that is no literal reads what the parameter
  carries, as `parts[0]` does;
- in a role's builder, a value built from a parameter, as `dict(ctx)`, `{**ctx}` and the
  loop variable of `ctx.values()` are. Any key may read a secret from it, so it carries
  what a parameter does. A library module is checked with every parameter standing for a
  secret, and its code builds lists of its parameters, so there the check follows only a
  copy: a call handed a parameter or of its `copy`, `values` or `items`, a `**` spread, a
  dict comprehension of its values, an `and` or `or` of one, a name it is stored into or
  under, and a function's return. A copy carries a parameter. A copy of its `values()` or
  `items()`, however a name, a call or an `or` passes it on, carries `DERIVED`, and its
  loop variable and its items carry a parameter. A key built on a secret reads a secret
  from any of them.
  In a role's builder only its entry is called from outside: `manifests`, or the `verify`
  or `precheck` of a Job kind, whichever `renderer.builders.role.build` runs. So a
  parameter of any other plain function that is only ever called by name carries what its
  call sites hand it and its defaults give it, and nothing more. Its `*args` and
  `**kwargs` hold what a call hands them. A library function, a method, a lambda, a decorated function and a function named
  as a value keep the rule: the check cannot read every call.

It follows each through the names it is bound to, a starred name and a `match` capture
among them, through the items and the iteration of a holder, and into the parameters and
out of the returns of the module's own functions. A
secret may then sit in a bare f-string field, as a dict value, as an element, on the right
of a store into a name, or of a single assignment into an item of a name (`d["k"] = secret`),
in the `return` of a function that is called by name, and as an argument to a library shape, to a function of the
module or to a call that fills a holder. A holder may also be indexed, iterated, unpacked,
stored into a slice, matched by a pattern that takes it apart, and asked for its items.
`secret_holders` names more: a call such as `list(held)` that hands its items on whole, a
`str.join` of a list display, `a | b`, and `sorted`, `len` and a test of a dict whose keys
hold no secret. It also reads a dict that a name holds alone by its literal keys, so
`held["name"].lower()` passes when `"name"` holds no secret. Text
a parameter was written into may be the key a subscript reads, as in
`ctx[f"app_{component}_limit"]`, and text a known secret was written into may not. Every
other position is refused: an operand, a slice, a method, a comparison, a test, a `match` pattern that compares, an error's message, and an argument to
anything else. So is each way out that the check cannot follow to its reader: a `yield`,
a method's `return`, a function of the module passed or bound as a value, and a library
function, a library module or a package above them named anywhere but as a call's callee,
as `f = payload` and `mod = builders.payload` name one. So is a store onto an
attribute or into an item under a chain no name roots (`store()["k"] = secret`), and so is
an assignment, an annotated or augmented assignment, a walrus, a `for` or comprehension
target or a `match` capture in a class body, whatever its value carries, a parameter or a
copy of one among them, because the check reads no class attribute. A function's defaults
and decorators count as the class body they sit in. So is an item of an item
(`d["k"]["j"] = secret`), which indexes `d["k"]`. So is an item of a name that a tuple, a
list or a star unpacks into, or that a `for` or comprehension binds, because the check
binds each name under such a target and refuses the index. So is a secret or text that is
no holder, unpacked by a tuple, a list or a star or stored into a slice, because each
iterates it and text yields its characters. The check judges by kind, so a holder whose
items are characters, as `[*text]` and the result of `plain(...)` are, is not covered.
`secret_unreadable` refuses each formatter handed anything but literals, each read of a
variable by its name and each read of an attribute by a computed name, and this module
refuses `%` on text whose operand a parameter built. The one formatter it passes is a
literal template of bare fields over literal-key reads, as `"{}:{}".format(c["domain"],
c["port"])` is, and this module refuses each such read that gives a secret.

A library shape is a function of `renderer.builders` or a module under it, through whatever
import reaches it: `from renderer import builders` and `import renderer` reach one too. The
check does not follow text into one: a library module is checked on its own, where the secret
is a parameter. Nor does it follow `ctx`, a copy of it or a library parameter into a callee
that is neither a function of the module nor a library shape. `SecretRef` covers each of
these: it raises on every use but a format with no spec. So the check has six bounds, and a
test pins each:

- a library function that transforms a string it was handed with a secret already written
  into it, without an f-string of its own;
- a library function that reads a secret by a literal key that names no secret, from a dict
  a role built, as `data["password"]` reads one, or from one it built around a parameter,
  as `{"all": ctx}["all"]` reads `ctx`. A library reads the role's `ctx` by its keys, as
  `ctx["domain"]` does, so the check cannot tell them apart;
- a callee outside the module and the library that formats the value itself, as
  `jinja2.Template('{{ "{}".format(redis_password) }}').render(ctx)` does;
- a library function that hands a parameter to `plain` or `unwrap` and transforms what
  comes back. `SecretRef` no longer covers that value;
- text that sits as an item of a holder and a tuple target unpacks, as `for a, b in [text]`
  does. A holder of tuples is unpacked the same way and cannot be told apart from it;
- a library path with a name in CapWords or UPPER_CASE, passed or bound as a value. The
  check reads such a path as a class, a member or a constant, as `Manifest` and
  `Kind.HOLDER` are, so a library function named that way escapes it.

`renderer.renderer_lib.digest8` and `renderer.renderer_lib.digest_job` hash what they are
handed and live outside `renderer.builders`, so a secret a role hands either is refused at
the call. No library module calls either. A library function that hashes text it was handed
is the first bound above.

`renderer.builders.role.build` runs the check on a role's builder before the builder runs.
"""

import ast
from collections.abc import Collection, Iterable, Iterator
from typing import TypeIs

from renderer.builders import secret_imports as sources
from renderer.builders.secret_holders import Holders
from renderer.builders.secret_kinds import (
    STORED,
    Kind,
    asks_for_values,
    call_arguments,
    class_body_values,
    copied,
    handed,
    in_class_body,
    item_kind,
    names_in,
    paired,
    position,
    raise_kind,
    split_target,
    stores_out_of_reach,
    text_kind,
    tracked,
)
from renderer.builders.secret_patterns import captures, tests
from renderer.builders.secret_unreadable import FORMATTERS, callee, unreadable

# Its text holds each secret its template names.
PAYLOAD = "payload"
# Each turns every `SecretRef` it is handed back into plain text.
UNWRAPPERS = {"plain", "unwrap"}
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
        # A role's builder holds `ctx` itself, so any value built from it may hand a secret
        # on. A library module, where every parameter stands for a secret, follows only what
        # `copied` names, because its lists of parameters hold none.
        self.follows_derived = entry is not None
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
        self.imports = sources.imports(tree)
        # What `kind` gave each node since the last bind, which may change any of them.
        self.known: dict[ast.expr, Kind | None] = {}
        self._index(tree, tree)
        self.holders = Holders(tree, self.parent, self.imports, self.kind)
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
            carried = None if self._is_closed(child, node) else Kind.PARAMETER
            self.names[child] = {a.arg: carried for a in parameters}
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
        self, node: ast.AST, name: str, kind: Kind | None, outward: bool = False
    ) -> bool:
        """Bind `name` in the scope of `node`, and in each scope around it for a name it shares.

        Args:
            node: What binds the name: a name, or a capture in a match pattern.
            name: The name bound.
            kind: What it carries.
            outward: The bind fills what the name already holds, so the name may be an
                enclosing function's.
        """
        scope = self.scope[node]
        if not outward and name not in self.declared_outer.get(scope, ()):
            return raise_kind(self.names[scope], name, kind)
        outer = [raise_kind(self.names[s], name, kind) for s in self._enclosing(scope)]
        return any(outer)

    def _bind(self, node: ast.AST) -> bool:
        self.known.clear()
        if isinstance(node, ast.Assign):
            return any([self._bind_target(t, node.value) for t in node.targets])
        if isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
            return self._bind_target(node.target, node.value)
        if isinstance(node, ast.AugAssign):
            return self._bind_root(node.target, self.kind(node.value))
        if isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            items = self._bind_items(node.target, self.kind(node.iter))
            return any([items, self._bind_values(node.target, node.iter)])
        if isinstance(node, ast.Call):
            return self._bind_call(node)
        if isinstance(node, ast.Match):
            subject = self.kind(node.subject)
            bound = [
                capture
                for case in node.cases
                for capture in captures(case.pattern, subject, self._holder, self._read)
            ]
            return any([self._raise_name(*capture) for capture in bound])
        if isinstance(node, _SCOPES):
            return self._bind_defaults(node)
        function = self.scope.get(node)
        if (
            isinstance(node, ast.Return)
            and node.value is not None
            and isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        ):
            return raise_kind(self.returns, function.name, self.kind(node.value))
        return False

    def _bind_target(self, target: ast.expr, value: ast.expr) -> bool:
        if isinstance(target, ast.Name):
            return self._raise_name(target, target.id, self.kind(value))
        if not isinstance(target, ast.Tuple | ast.List):
            return self._bind_root(target, self.kind(value))
        if pairs := paired(target, value):
            return any([self._bind_target(t, v) for t, v in pairs])
        return self._bind_items(target, self.kind(value))

    def _bind_items(self, target: ast.expr, kind: Kind | None) -> bool:
        """Bind each name in `target` to what an item of a value of `kind` carries.

        A starred name holds a list of the items.
        """
        held = self._holder([kind])
        if held is None:
            return False
        starred = [s for s in ast.walk(target) if isinstance(s, ast.Starred)]
        rest = {id(n) for s in starred for n in ast.walk(s)}
        bound = [
            (n, held if id(n) in rest else item_kind(held)) for n in names_in(target)
        ]
        return any([self._raise_name(n, n.id, k) for n, k in bound])

    def _bind_values(self, target: ast.expr, iterable: ast.expr) -> bool:
        """Bind each name in `target` to a parameter when `iterable` gives a copy's values."""
        if self.follows_derived or self.kind(iterable) is not Kind.DERIVED:
            return False
        names = names_in(target)
        return any([self._raise_name(n, n.id, Kind.PARAMETER) for n in names])

    def _bind_root(self, target: ast.expr, kind: Kind | None) -> bool:
        """Bind the name `target` is stored into or under: `d` for `d[k] = v` and `d |= v`."""
        root = target
        while isinstance(root, ast.Subscript | ast.Attribute):
            root = root.value
        if not isinstance(root, ast.Name):
            return False
        if tracked(kind):
            stored = kind if root is target else Kind.HOLDER
        else:
            # In a library module, a parameter stored into or under a name copies it.
            stored = Kind.DERIVED if self._holder([kind]) else kind
        return self._raise_name(root, root.id, stored, outward=True)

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
            filled = self._holder(self.kind(a) for a in call_arguments(call))
            copy = self._copy(call) if function.attr == "update" else None
            return self._bind_root(function.value, filled or copy)
        if not isinstance(function, ast.Name):
            return False
        bound = [
            (self.names[definition], *parameter)
            for definition in self.functions.get(function.id, [])
            for parameter in handed(
                definition.args, call, self.names[definition], self.kind, self._holder
            )
        ]
        return any([raise_kind(names, name, kind) for names, name, kind in bound])

    def kind(self, node: ast.expr) -> Kind | None:
        """What `node` carries, or None for a value the check does not track."""
        if node not in self.known:
            self.known[node] = self._kind(node)
        return self.known[node]

    def _kind(self, node: ast.expr) -> Kind | None:
        if self.holders.knows(node):
            return self.holders.known(node)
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
            return self._holder(self.kind(v) for v in node.values) or self._copy(node)
        if isinstance(node, _DISPLAYS):
            return self._holder(self.kind(e) for e in node.elts)
        if isinstance(node, _COMPREHENSIONS):
            return self._holder([self.kind(node.elt)])
        if isinstance(node, ast.DictComp) and node.value is not None:
            return self._holder([self.kind(node.value)]) or self._copy(node)
        if isinstance(node, ast.Subscript):
            return self._read(self.kind(node.value), node.slice)
        if isinstance(node, ast.Call) and self._is_modelled(node):
            return self._call_kind(node)
        if isinstance(node, ast.Call) and self._gets_from_a_parameter(node):
            read = self._read(Kind.PARAMETER, node.args[0])
            default = self._derived(self.kind(a) for a in call_arguments(node)[1:])
            return max((k for k in (read, default) if k), default=None)
        # Any other expression built on a secret is one, so a name bound to it stays tracked,
        # and one built on a parameter may hold a secret, as `dict(ctx)` does.
        children = (
            [node.func, *call_arguments(node)]
            if isinstance(node, ast.Call)
            else [c for c in ast.iter_child_nodes(node) if isinstance(c, ast.expr)]
        )
        built = self._derived(self.kind(c) for c in children)
        return max(filter(None, (built, self._copy(node))), default=None)

    def _read(self, base: Kind | None, key: ast.expr) -> Kind | None:
        """What `key` reads from a value of `base`."""
        if base is Kind.HOLDER or self._names_a_key(key):
            return Kind.SECRET
        if base is Kind.DERIVED and not self.follows_derived:
            base = Kind.PARAMETER  # an item of a library parameter's values
        if base is Kind.PARAMETER:
            plain = isinstance(key, ast.Constant) and isinstance(key.value, str)
            # A key built on a secret reads what any value built on one carries.
            keyed = text_kind([self.kind(key)], Kind.HOLDER)
            return keyed or (None if plain else Kind.PARAMETER)
        return self._derived([base, self.kind(key)])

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
        return Kind.DERIVED if carried and self.follows_derived else None

    def _derived(self, kinds: Iterable[Kind | None]) -> Kind | None:
        """What an expression built from values of `kinds` carries."""
        carried = [k for k in kinds if k is not None]
        built = text_kind(carried, Kind.HOLDER)
        return built or (Kind.DERIVED if carried and self.follows_derived else None)

    def _copy(self, node: ast.expr) -> Kind | None:
        """What `node` carries as a copy `copied` names in a library module, else None.

        `Kind.DERIVED` marks a copy of a parameter's values, as `sorted(ctx.values())` is.
        """
        kinds = set() if self.follows_derived else set(map(self.kind, copied(node)))
        if Kind.DERIVED in kinds or (asks_for_values(node) and Kind.PARAMETER in kinds):
            return Kind.DERIVED
        return Kind.PARAMETER if Kind.PARAMETER in kinds else None

    def _gets_from_a_parameter(self, call: ast.Call) -> bool:
        """Whether `call` is `.get()` of a parameter, which reads what a subscript does."""
        function = call.func
        if not isinstance(function, ast.Attribute) or function.attr != "get":
            return False
        return bool(call.args) and self.kind(function.value) is Kind.PARAMETER

    def _is_local(self, function: ast.expr) -> bool:
        return isinstance(function, ast.Name) and function.id in self.functions

    def _is_modelled(self, node: ast.AST) -> TypeIs[ast.expr]:
        """Whether the check knows what `node` gives, and so reads it where it stands."""
        if isinstance(node, ast.expr) and self.holders.knows(node):
            return True
        if not isinstance(node, ast.Call):
            return False
        function = node.func
        if self._is_local(function) or sources.library_shape(function, self.imports):
            return True
        if not isinstance(function, ast.Attribute):
            return False
        reads_a_key = bool(node.args) and self._names_a_key(node.args[0])
        return self.kind(function.value) is Kind.HOLDER or (
            function.attr == "get" and reads_a_key
        )

    def _call_kind(self, call: ast.Call) -> Kind | None:
        """What a modelled call returns."""
        function = call.func
        if isinstance(function, ast.Name) and function.id in self.functions:
            return self.returns.get(function.id)
        shape = sources.library_shape(function, self.imports)
        kinds = [self.kind(a) for a in call_arguments(call)]
        if shape in UNWRAPPERS:
            return Kind.HOLDER if self._holder(kinds) else None
        if shape is not None and shape != PAYLOAD:
            # A shape can return text, so what it returns is no holder to index.
            return text_kind(kinds, Kind.HOLDER)
        return Kind.SECRET

    def refusals(self) -> Iterator[str]:
        yield from unreadable(self.tree, self.parent)
        for node in ast.walk(self.tree):
            if isinstance(node, ast.expr) and self._formats_with_percent(node):
                yield (
                    f"line {node.lineno}: % interpolates a parameter's value where "
                    "the check cannot read; write an f-string"
                )
            if isinstance(node, ast.Match):
                subject = self.kind(node.subject)
                for case in node.cases:
                    for part in tests(case.pattern, subject, self._holder, self._read):
                        yield f"line {part.lineno}: a match pattern tests a secret"
                    if in_class_body(node, self.parent):
                        found = captures(
                            case.pattern, subject, self._holder, self._read
                        )
                        for part, _, kind in found:
                            if kind is not None:
                                yield f"line {part.lineno}: {STORED}"
            for stored in class_body_values(node, self.parent):
                if self.kind(stored) is not None:
                    yield f"line {stored.lineno}: {STORED}"
            if split := split_target(node, self.kind):
                yield (
                    f"line {split.lineno}: a secret is unpacked or stored into a slice, "
                    "which iterates it"
                )
            if isinstance(node, ast.expr) and (escaped := self._escapes(node)):
                yield (
                    f"line {node.lineno}: {escaped} is passed or bound, where the check "
                    "cannot follow its call"
                )
            # An expression built on a secret holds the refused use one level down, so
            # judging it too would report one mistake once per level.
            if not (isinstance(node, _CARRIERS) or self._is_modelled(node)):
                continue
            if isinstance(getattr(node, "ctx", None), ast.Store | ast.Del):
                continue
            kind = self.kind(node)
            if kind is not None and tracked(kind) and not self._allowed(node, kind):
                yield f"line {node.lineno}: {position(self.parent[node])}"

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
        if self.holders.allows(node, kind):
            return True
        if isinstance(parent, ast.Assign | ast.AnnAssign):
            return node is parent.value and self._is_followed(parent)
        if isinstance(parent, ast.Return):
            return self._is_followed(parent)
        if isinstance(parent, ast.Expr | ast.Starred | ast.NamedExpr):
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
        if isinstance(parent, ast.AugAssign):
            return holder and node is parent.value and not stores_out_of_reach(parent)
        if isinstance(parent, ast.Subscript):
            return holder and node is parent.value
        if isinstance(parent, ast.For | ast.AsyncFor | ast.comprehension):
            return holder and node is parent.iter and not stores_out_of_reach(parent)
        if isinstance(parent, ast.Match):
            # Its patterns take the holder apart, and `tests` refuses each that compares.
            return holder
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
        return not stores_out_of_reach(statement)

    def _escapes(self, node: ast.expr) -> str | None:
        """What `node` names without calling it that may return a secret, or None.

        That is a function of the module whose return is tracked and that no local name
        shadows, or a library function, module or package whatever name shadows it. Either,
        passed or bound as a value, is called where the check cannot tell.
        """
        parent = self.parent.get(node)
        path = sources.value_path(node, parent)
        if path and sources.is_library_value(node, parent, self.imports):
            return "a library function or module"
        scopes = self._enclosing(self.scope[node])
        if not tracked(self.returns.get(path or "")) or any(
            path in self.names[s] for s in scopes
        ):
            return None
        return "a function that returns a secret"

    def _takes(self, call: ast.AST, kind: Kind) -> bool:
        """Whether `call` is one a value of `kind` may be an argument of."""
        if not isinstance(call, ast.Call):
            return False
        function = call.func
        if self._is_local(function) or sources.library_shape(function, self.imports):
            return True
        if isinstance(function, ast.Attribute) and function.attr in _FILLERS:
            return True
        # `refusals` reports a formatter once, for the call itself, unless the check reads
        # its template; then it takes no secret.
        if callee(function) in FORMATTERS:
            return not self.holders.knows(call)
        # An error may name a parameter. It may not name what the module knows is a secret,
        # because a failed render prints the error.
        raised = self.parent[call]
        in_an_error = isinstance(raised, ast.Raise) and raised.exc is call
        return kind is Kind.WRITTEN and in_an_error


def _defaults(arguments: ast.arguments) -> list[ast.expr]:
    return [*arguments.defaults, *(d for d in arguments.kw_defaults if d)]
