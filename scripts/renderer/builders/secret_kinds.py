"""What a value in a builder carries, for `secret_uses.refused_uses`, and where it is refused.

`Kind` orders what a value may carry from the least restricted to the most, so a name that
two values reach is bound to the greater. `position` words a refusal from the node that
holds the refused value.
"""

import ast
from collections.abc import Iterable, Mapping
from enum import IntEnum

_BODIES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.Module)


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


def stores_out_of_reach(statement: ast.AST, parent: Mapping[ast.AST, ast.AST]) -> bool:
    """Whether a store by `statement` lands where the check cannot follow it to a reader.

    That is an unreachable target, and any store in a class body, whose names are read as the
    class's attributes. `parent` maps each node of the tree to the one that holds it.
    """
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, ast.AnnAssign | ast.AugAssign | ast.comprehension):
        targets = [statement.target]
    elif isinstance(statement, ast.For | ast.AsyncFor):
        targets = [statement.target]
    else:
        return False
    holder = parent[statement]
    while not isinstance(holder, _BODIES):
        holder = parent[holder]
    return isinstance(holder, ast.ClassDef) or any(map(unreachable_store, targets))


STORED = "a secret is stored on an attribute or in a class body, or under a target no name roots"


def position(parent: ast.AST, parents: Mapping[ast.AST, ast.AST]) -> str:
    """Where a refused secret sits, from the node that holds it, for the message."""
    if stores_out_of_reach(parent, parents):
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
