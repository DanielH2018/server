"""Which library function a call reaches, for `secret_uses.refused_uses`.

A library shape is a function of `renderer.builders` or a module under it, through whatever
import reaches it: `from renderer import builders` and `import renderer` reach one too.
`imports` reads the names a module binds by an import, and `library_shape` names the
function a call reaches through them.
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
    root, _, rest = (_dotted(function) or "").partition(".")
    path = ".".join(filter(None, [bound.get(root), rest]))
    owner, _, name = path.rpartition(".")
    in_library = owner == LIBRARY or owner.startswith(f"{LIBRARY}.")
    return name if root in bound and in_library else None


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
