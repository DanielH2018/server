"""What a value in a builder carries, for `secret_uses.refused_uses`, and where it is refused.

`Kind` orders what a value may carry from the least restricted to the most, so a name that
two values reach is bound to the greater. `position` words a refusal from the node that
holds the refused value. `handed` says what a call hands each parameter, and `copied` what
a library module's copy of a parameter is made of.
"""

import ast
from collections.abc import Callable, Iterable, Iterator, Mapping
from enum import IntEnum
from itertools import takewhile

_BODIES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.Module)
_VALUES = {"values", "items"}
_CONTENTS = _VALUES | {"copy"}


class Kind(IntEnum):
    """What a value carries, from the least restricted to the most."""

    # A literal string key that names no secret reads nothing from it, as `ctx["port"]` does.
    PARAMETER = 1
    # Built from a parameter, as `dict(ctx)` is: any key may read a secret from it.
    DERIVED = 2
    HOLDER = 3
    # Text an f-string wrote a parameter into: a secret, except that an error may name it.
    WRITTEN = 4
    SECRET = 5


def raise_kind(names: dict[str, Kind | None], name: str, kind: Kind | None) -> bool:
    """Bind `name` to `kind` when that is more than it carries, and say whether it rose."""
    if kind is None or (names.get(name) or 0) >= kind:
        return False
    names[name] = kind
    return True


def tracked(kind: Kind | None) -> bool:
    """Whether `kind` is a secret, text or a holder, and no parameter or copy of one."""
    return kind is not None and kind >= Kind.HOLDER


def item_kind(held: Kind | None) -> Kind | None:
    """What an item of a holder that carries `held` carries."""
    if held is None:
        return None
    return Kind.SECRET if tracked(held) else Kind.DERIVED


def text_kind(kinds: Iterable[Kind | None], least: Kind) -> Kind | None:
    """What text built from values of `kinds` carries, counting those of `least` and above."""
    built = [k for k in kinds if k is not None and k >= least]
    if any(k in (Kind.HOLDER, Kind.SECRET) for k in built):
        return Kind.SECRET
    return Kind.WRITTEN if built else None


def unreachable_store(target: ast.expr) -> bool:
    """Whether a store into `target` lands where the check cannot follow it to a reader.

    That is an attribute, and an item under a chain that no name roots, as `f()["k"]` is.
    The names a tuple, a list or a star unpacks into are each judged alone.
    """
    if isinstance(target, ast.Tuple | ast.List):
        return any(map(unreachable_store, target.elts))
    if isinstance(target, ast.Starred):
        return unreachable_store(target.value)
    while isinstance(target, ast.Subscript):
        target = target.value
    return not isinstance(target, ast.Name)


def stores_out_of_reach(statement: ast.AST) -> bool:
    """Whether a store by `statement` lands where the check cannot follow it to a reader.

    That is a target that `unreachable_store` names. A store in a class body is the other
    such place, and `class_body_values` names each value one stores.
    """
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AnnAssign | ast.AugAssign | ast.comprehension):
        targets = [statement.target]
    elif isinstance(statement, ast.For | ast.AsyncFor):
        targets = [statement.target]
    else:
        return False
    return any(map(unreachable_store, targets))


def class_body_values(
    statement: ast.AST, parent: Mapping[ast.AST, ast.AST]
) -> list[ast.expr]:
    """Each value `statement` stores into a class body; none for a store elsewhere.

    The check reads no class attribute, so a class body's name escapes it whatever the value
    carries: a parameter or a copy of one as much as a secret. A walrus is such a store, a
    `for` or a comprehension stores from its iterable, and an unpacking that a display pairs
    stores each of its elements.
    """
    if isinstance(statement, ast.For | ast.AsyncFor | ast.comprehension):
        values = [statement.iter]
    elif isinstance(statement, ast.Assign):
        values = [v for t in statement.targets for v in _stored(t, statement.value)]
    elif isinstance(statement, ast.AnnAssign | ast.AugAssign | ast.NamedExpr):
        values = [statement.value] if statement.value else []
    else:
        return []
    return values if in_class_body(statement, parent) else []


def _stored(target: ast.expr, value: ast.expr) -> list[ast.expr]:
    pairs = paired(target, value)
    return [v for t, held in pairs for v in _stored(t, held)] if pairs else [value]


def in_class_body(node: ast.AST, parent: Mapping[ast.AST, ast.AST]) -> bool:
    """Whether a name that `node` binds lands in a class body, as the class's attribute.

    A function's defaults and decorators are evaluated in the body around it, so a name one
    of them binds lands there.
    """
    child, holder = node, parent[node]
    while not isinstance(holder, _BODIES) or _outside(child, holder):
        child, holder = holder, parent[holder]
    return isinstance(holder, ast.ClassDef)


def _outside(child: ast.AST, function: ast.AST) -> bool:
    """Whether `child`, held by `function`, is evaluated outside the function's own body."""
    if isinstance(function, ast.Lambda):
        return child is not function.body
    if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
        return not any(child is statement for statement in function.body)
    return False


def paired(target: ast.expr, value: ast.expr) -> list[tuple[ast.expr, ast.expr]] | None:
    """Each (target, value) of an unpacking that a tuple or a list display matches one for one.

    None when `value` is no such display, or a star leaves no telling which element each
    target takes.
    """
    if not (
        isinstance(target, ast.Tuple | ast.List)
        and isinstance(value, ast.Tuple | ast.List)
    ):
        return None
    starred = any(isinstance(e, ast.Starred) for e in [*target.elts, *value.elts])
    if starred or len(value.elts) != len(target.elts):
        return None
    return list(zip(target.elts, value.elts, strict=True))


def _item(target: ast.expr, container: Kind | None) -> Kind | None:
    """What an item of `container` hands `target`, which unpacks it when it is a tuple."""
    unpacked = isinstance(target, ast.Tuple | ast.List) and tracked(container)
    return Kind.HOLDER if unpacked else item_kind(container)


def splits_text(target: ast.expr, kind: Kind | None) -> bool:
    """Whether storing a value of `kind` into `target` iterates one that is no holder.

    An unpack and a slice store each iterate the value. `SecretRef` has no `__iter__`, so a
    display of secrets is the one thing either may take, and the check cannot tell text an
    f-string wrote from a `SecretRef`. A starred name takes a list of the items. An item
    that a tuple target unpacks may be a display, and the check cannot tell it from text.
    """
    if not tracked(kind):
        return False
    if isinstance(target, ast.Starred):
        return splits_text(target.value, Kind.HOLDER)
    if isinstance(target, ast.Tuple | ast.List):
        return kind is not Kind.HOLDER or any(
            splits_text(t, _item(t, kind)) for t in target.elts
        )
    sliced = isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Slice)
    return sliced and kind is not Kind.HOLDER


def split_target(
    statement: ast.AST, kind_of: Callable[[ast.expr], Kind | None]
) -> ast.expr | None:
    """The target of `statement` that iterates a value that is no holder, or None.

    Args:
        statement: Any node. Only an assignment, a `for` and a comprehension store.
        kind_of: What an expression carries.
    """
    if isinstance(statement, ast.For | ast.AsyncFor | ast.comprehension):
        held = _item(statement.target, kind_of(statement.iter))
        return statement.target if splits_text(statement.target, held) else None
    if isinstance(statement, ast.Assign | ast.AnnAssign) and statement.value:
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )

        def splits(target: ast.expr, value: ast.expr) -> bool:
            if pairs := paired(target, value):
                return any(splits(t, v) for t, v in pairs)
            return splits_text(target, kind_of(value))

        return next((t for t in targets if splits(t, statement.value)), None)
    return None


STORED = "a secret is stored on an attribute or in a class body, or under a target no name roots"


def position(parent: ast.AST) -> str:
    """Where a refused secret sits, from the node that holds it, for the message."""
    if stores_out_of_reach(parent):
        return STORED
    if isinstance(parent, ast.keyword | ast.Call):
        return "a secret is passed to a call that is no library shape"
    if isinstance(parent, ast.Attribute):
        return f"a secret's .{parent.attr} is read"
    if isinstance(parent, ast.Subscript):
        return "a secret is indexed or sliced"
    if isinstance(parent, ast.BinOp | ast.AugAssign):
        return f"a secret is an operand of {type(parent.op).__name__}"
    if isinstance(parent, ast.FormattedValue):
        return "a secret is interpolated with a conversion or a format spec"
    if isinstance(parent, ast.For | ast.AsyncFor | ast.comprehension):
        return "a secret is iterated"
    if isinstance(parent, ast.Dict):
        return "a secret is a dict key"
    if isinstance(parent, ast.Return | ast.Yield | ast.YieldFrom):
        return (
            "a secret leaves a method or a generator, where the check cannot follow it"
        )
    if isinstance(parent, ast.Assign | ast.AnnAssign):
        return STORED
    return f"a secret sits in a {type(parent).__name__}"


def handed(
    arguments: ast.arguments,
    call: ast.Call,
    names: Iterable[str],
    kind_of: Callable[[ast.expr], Kind | None],
    holder: Callable[[Iterable[Kind | None]], Kind | None],
) -> Iterator[tuple[str, Kind | None]]:
    """What `call` hands each parameter of a function that takes `arguments`, as (name, kind).

    `*args` holds each positional value past the named parameters, and `**kwargs` each
    keyword that names none of them. A value past the first star may reach any of `names`.

    Args:
        arguments: The function's parameters.
        call: A call of the function.
        names: Each name the function binds.
        kind_of: What an expression carries.
        holder: What a holder of values of the kinds it is given carries.
    """
    positional = [*arguments.posonlyargs, *arguments.args]
    plain = list(takewhile(lambda a: not isinstance(a, ast.Starred), call.args))
    for parameter, value in zip(positional, plain, strict=False):
        yield parameter.arg, kind_of(value)
    by_name = {a.arg for a in [*arguments.args, *arguments.kwonlyargs]}
    named = [k for k in call.keywords if k.arg is not None]
    for keyword in named:
        if keyword.arg in by_name:
            yield keyword.arg, kind_of(keyword.value)
    loose = [k.value for k in named if k.arg not in by_name]
    extra = [(arguments.vararg, plain[len(positional) :]), (arguments.kwarg, loose)]
    for variadic, values in extra:
        if variadic:
            yield variadic.arg, holder(map(kind_of, values))
    # From the first star on, no telling which parameter takes a value.
    spread = [*call.args[len(plain) :]]
    spread += [k.value for k in call.keywords if k.arg is None]
    spread_kind = holder(map(kind_of, spread))
    held = {a.arg for a, _values in extra if a}
    for name in names:
        yield name, spread_kind if name in held else item_kind(spread_kind)


def copied(node: ast.expr) -> list[ast.expr]:
    """What `node` makes a copy of, when a parameter among them makes it one in a library.

    A copy is a call handed a parameter, or a call of its `copy`, `values` or `items`; a
    dict display that spreads one with `**`; a dict comprehension whose values are one; and
    an `and` or `or` with one as an operand. A list, tuple or set display of parameters is
    none, nor is a dict display that holds one as a value.
    """
    if isinstance(node, ast.Call):
        function = node.func
        if isinstance(function, ast.Attribute) and function.attr in _CONTENTS:
            return [*call_arguments(node), function.value]
        return call_arguments(node)
    if isinstance(node, ast.Dict):
        return [v for k, v in zip(node.keys, node.values, strict=True) if k is None]
    if isinstance(node, ast.DictComp) and node.value is not None:
        return [node.value]
    if isinstance(node, ast.BoolOp):
        return node.values
    return []


def asks_for_values(node: ast.expr) -> bool:
    """Whether `node` calls `.values()` or `.items()`, whose loop variable holds a value."""
    function = getattr(node, "func", None)
    return isinstance(function, ast.Attribute) and function.attr in _VALUES


def joins_whole(call: ast.Call, kind_of: Callable[[ast.expr], Kind | None]) -> bool:
    """Whether `call` is `"sep".join([a, b])`, which writes each element whole.

    The separator is a str literal, which no builder can rebind a method of. The argument
    is a list or tuple display, with no star and no holder element, that holds a secret. A
    name or a generator reads where the check cannot.
    """
    function = call.func
    if not (isinstance(function, ast.Attribute) and function.attr == "join"):
        return False
    separator = function.value
    if not (isinstance(separator, ast.Constant) and isinstance(separator.value, str)):
        return False
    shown = call.args[0] if len(call.args) == 1 and not call.keywords else None
    if not isinstance(shown, ast.List | ast.Tuple):
        return False
    if any(isinstance(element, ast.Starred) for element in shown.elts):
        return False
    return tracked(kind_of(shown)) and Kind.HOLDER not in map(kind_of, shown.elts)


def names_in(target: ast.expr) -> list[ast.Name]:
    return [n for n in ast.walk(target) if isinstance(n, ast.Name)]


def call_arguments(call: ast.Call) -> list[ast.expr]:
    return [*call.args, *(keyword.value for keyword in call.keywords)]
