"""Which library function a call reaches, for `secret_uses.refused_uses`.

A library shape is a function of `renderer.builders` or a module under it, through whatever
import reaches it: `from renderer import builders` and `import renderer` reach one too.
`imports` reads the names a module binds by an import, and `library_shape` names the
function a call reaches through them. `value_path` tells a name or a path read as a value,
and `is_library_value` tells one that names a library callable, which the check cannot
follow to its call.
"""

import ast
from collections.abc import Iterator, Mapping

LIBRARY = "renderer.builders"


def imports(tree: ast.Module) -> dict[str, str]:
    """Each name `tree` binds by an import, mapped to the dotted path of what it names.

    `import a.b` binds `a` to the package `a`, and `import a.b as c` binds `c` to `a.b`.
    """
    return dict(_bound(tree))


def library_shape(function: ast.expr, bound: Mapping[str, str]) -> str | None:
    """The library function a call of `function` calls, through the names `bound` holds."""
    owner, _, name = (imported_path(function, bound) or "").rpartition(".")
    in_library = owner == LIBRARY or owner.startswith(f"{LIBRARY}.")
    return name if in_library else None


def imported_path(node: ast.expr, bound: Mapping[str, str]) -> str | None:
    """The dotted path of a name or a chain of attributes whose root an import binds.

    `bound` is what `imports` read. None for anything else.
    """
    root, _, rest = (_dotted(node) or "").partition(".")
    if root not in bound:
        return None
    return ".".join(filter(None, [bound[root], rest]))


def value_path(node: ast.expr, parent: ast.AST | None) -> str | None:
    """`node`'s dotted path, when `node` is a name or a path read and not called.

    `parent` is the node `node` sits in.
    """
    if not isinstance(node, ast.Name | ast.Attribute) or not isinstance(
        node.ctx, ast.Load
    ):
        return None
    called = isinstance(parent, ast.Call) and parent.func is node
    return None if called else _dotted(node)


def is_library_value(
    node: ast.expr, parent: ast.AST | None, bound: Mapping[str, str]
) -> bool:
    """Whether `node` is a whole path to a library callable, through the names `bound` holds.

    That is a library function, a library module or a package above them, as `payload`,
    `builders.payload` and `renderer` are. `parent` is the node `node` sits in: the inner
    `a.b` of `a.b.c` is judged as `a.b.c`, unless `c` is a dunder, as in `payload.__call__`.
    A path with a name in CapWords or UPPER_CASE reads a class, a member or a constant, as
    `Manifest` and `Kind.HOLDER.value` do, so it is none.
    """
    root, _, rest = (_dotted(node) or "").partition(".")
    inner = isinstance(parent, ast.Attribute) and parent.value is node
    then = parent.attr if inner and isinstance(parent, ast.Attribute) else "__"
    if root not in bound or not then.startswith("__"):
        return False
    path = ".".join(filter(None, [bound[root], rest]))
    reaches = path == LIBRARY or path.startswith(f"{LIBRARY}.")
    named = all(part.lstrip("_")[:1].islower() for part in path.split("."))
    return (reaches or LIBRARY.startswith(f"{path}.")) and named


def _bound(tree: ast.Module) -> Iterator[tuple[str, str]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            yield from (
                (a.asname or a.name, f"{node.module}.{a.name}") for a in node.names
            )
        elif isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.partition(".")[0]
                yield (a.asname, a.name) if a.asname else (root, root)


def _dotted(node: ast.expr) -> str | None:
    """`a.b.c` for a chain of attributes read from a name, and None for anything else."""
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return owner and f"{owner}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else None
