"""Which first-party files a script's imports run, read from the source without running it.

`closure` answers for a script that ships away from the checkout: the files that must sit
beside it. `imports` and `files_run` resolve one file's imports, for `lib.stdlib_only`, which
picks the nodes itself.
"""

import ast
import sys
from collections.abc import Collection, Iterable, Iterator, Sequence
from pathlib import Path


class UnresolvedImport(ValueError):
    """A shipped script imports a name no shipped file and no standard-library module holds."""


def closure(
    script: Path, roots: Sequence[Path] = (), installed: Collection[str] = ()
) -> dict[str, Path]:
    """`script` and every file a run of it imports, each under the path it must sit at beside it.

    `script` comes first, under its own name. An import resolves in `script`'s directory, then
    in each of `roots`, and the file keeps its path below the one that holds it. An import
    inside a function counts, because the shipped script runs it too.

    Args:
        script: The script to follow.
        roots: Further directories to resolve imports in, in order.
        installed: The top-level packages the script finds installed where it runs.

    Raises:
        UnresolvedImport: An import names neither the standard library, an installed package nor
            a file under the directories, or is relative.
    """
    dirs = [script.parent, *roots]
    supplied = {*sys.stdlib_module_names, *installed}
    found = {script.name: script}
    todo = [script]
    while todo:
        path = todo.pop()
        for module, names in imports(path, ast.walk(ast.parse(path.read_text()))):
            for name in names or [""]:
                root, files = files_run(module, [name], dirs) or (path, [])
                if module.startswith("\0") or not (
                    files or module.partition(".")[0] in supplied
                ):
                    dotted = f"{module}.{name}".strip(".").rpartition("\0")[2]
                    raise UnresolvedImport(
                        f"{path} imports {dotted}, which is neither in the standard "
                        f"library nor under {', '.join(map(str, dirs))}"
                    )
                for file in files:
                    key = file.relative_to(root).as_posix()
                    if key not in found:
                        found[key] = file
                        todo.append(file)
    return found


def imports(path: Path, nodes: Iterable[ast.AST]) -> Iterator[tuple[str, list[str]]]:
    """Each import among `nodes` as (absolute dotted module, names imported from it)."""
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, []
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                yield f"{_relative(base)}{module}", [a.name for a in node.names]
            else:
                yield module, [a.name for a in node.names]


def _relative(base: Path) -> str:
    """A relative import's anchor, as a `\0<dir>\0` marker `files_run` resolves from `base`."""
    return f"\0{base}\0"


def files_run(
    module: str, names: list[str], dirs: Sequence[Path]
) -> tuple[Path, list[Path]] | None:
    """The directory `module` resolves under and every file importing it runs, or None."""
    if module.startswith("\0"):
        _, base, rest = module.split("\0")
        roots, parts = [Path(base)], [p for p in rest.split(".") if p]
    else:
        roots, parts = list(dirs), module.split(".")
    for root in roots:
        files, here, resolved = [], root, True
        for part in parts:
            here = here / part
            if here.with_suffix(".py").is_file():
                files.append(here.with_suffix(".py"))
                break
            if not here.is_dir():
                resolved = False
                break
            if (here / "__init__.py").is_file():
                files.append(here / "__init__.py")
        else:
            # Every part is a package, so each imported name may be a submodule of it.
            for name in names:
                if (here / f"{name}.py").is_file():
                    files.append(here / f"{name}.py")
                elif (here / name / "__init__.py").is_file():
                    files.append(here / name / "__init__.py")
        if resolved:
            return root, files
    return None
