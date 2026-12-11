"""What a builder's names reach in the library, `renderer.builders`, through its imports.

`from renderer.builders.payload import payload as text`, `from renderer import builders` and
`import renderer` each bind a name whose dotted paths may reach a library function.
`LibraryImports` resolves a name or a dotted path read from one of them to the library path
it names, so `secret_uses` can tell a library call from any other.
"""

import ast
from collections.abc import Iterator

LIBRARY = "renderer.builders"


class LibraryImports:
    """The names one module binds by an import, and what each dotted path from them reaches."""

    def __init__(self, tree: ast.Module) -> None:
        self.imports = dict(_imports(tree))

    def shape(self, function: ast.expr) -> str | None:
        """The library function a call of `function` calls, by its name, or None."""
        root, _, rest = (_dotted(function) or "").partition(".")
        path = ".".join(filter(None, [self.imports.get(root), rest]))
        owner, _, name = path.rpartition(".")
        return name if root in self.imports and _in_library(owner) else None

    def named_root(self, node: ast.expr) -> str | None:
        """The imported name `node` starts from, when `node` names a callable in the library.

        That is a library function, a library module or a package above them. A path whose
        last name is in CapWords or UPPER_CASE names a class, a member or a constant, so it
        gives None.
        """
        root, _, rest = (_dotted(node) or "").partition(".")
        if root not in self.imports:
            return None
        path = ".".join(filter(None, [self.imports[root], rest]))
        reaches = _in_library(path) or LIBRARY.startswith(f"{path}.")
        named = path.rpartition(".")[2].lstrip("_")[:1].islower()
        return root if reaches and named else None


def _imports(tree: ast.Module) -> Iterator[tuple[str, str]]:
    """Each name `tree` binds by an import, and the dotted path of what it names.

    `import a.b` binds `a` to the package `a`, and `import a.b as c` binds `c` to `a.b`.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            yield from (
                (a.asname or a.name, f"{node.module}.{a.name}") for a in node.names
            )
        elif isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.partition(".")[0]
                yield (a.asname, a.name) if a.asname else (root, root)


def _in_library(module: str) -> bool:
    return module == LIBRARY or module.startswith(f"{LIBRARY}.")


def _dotted(node: ast.expr) -> str | None:
    """`a.b.c` for a chain of attributes read from a name, and None for anything else."""
    if isinstance(node, ast.Attribute):
        owner = _dotted(node.value)
        return owner and f"{owner}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else None
