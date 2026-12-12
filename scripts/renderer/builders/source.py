"""A role builder's source files: parsed, checked for secret uses as one module, and loaded.

A builder is `builder.py`, plus any parts under `builder_lib/` that it and each other import
relatively (`from .builder_lib.grafana import grafana`). `refusals` reads every file as one
module, so a secret handed to a part's function is followed as one handed to the builder's
own. `loaded` compiles each file from its parsed tree, so a render reads and writes no
bytecode cache in the role.
"""

import ast
import copy
import importlib.abc
import re
import sys
from collections.abc import Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import CodeType, ModuleType
from typing import Any, override

from lib.repo_paths import BUILDER_FILE, BUILDER_LIB, builder_files
from renderer.builders.secret_state import Bindings, shared_changes
from renderer.builders.secret_uses import refused_uses

# The package each role's builder runs in, as `<PACKAGE>.<role>.builder`.
PACKAGE = "k8s_role_builder"
# The functions a render calls from outside the builder. Readers such as
# `lib.repo_paths.builder_defines` look for them in `builder.py` alone.
ENTRIES = frozenset({"manifests", "verify", "precheck"})
_LINE = re.compile(r"^line (\d+): ")

type Sources = Mapping[str, ast.Module]


def parse(role_dir: Path) -> dict[str, ast.Module]:
    """Each source file of the builder in `role_dir`, keyed by its path under the role.

    Raises:
        SyntaxError: A file does not parse.
    """
    return {
        path.relative_to(role_dir).as_posix(): ast.parse(path.read_text(), str(path))
        for path in builder_files(role_dir)
    }


def refusals(sources: Sources, keys: Collection[str], entry: str) -> list[str]:
    """`refused_uses` over every file of a builder read as one module, `entry` its way in.

    Each part's lines are shifted past the files before it and mapped back, so a refusal in a
    part names the part. The relative imports between the files are left out: the names they
    bind are functions the joined module defines.

    Raises:
        ValueError: Two files define one top-level name, or a part defines an entry function.
    """
    tree, starts = _joined(sources)
    found = []
    for refusal in refused_uses(tree, keys, entry):
        match = _LINE.match(refusal)
        if match is None or len(sources) == 1:
            found.append(refusal)
            continue
        line = int(match[1])
        start, rel = max(s for s in starts if s[0] < line)
        found.append(f"{rel} line {line - start}: {refusal[match.end() :]}")
    return found


def _joined(sources: Sources) -> tuple[ast.Module, list[tuple[int, str]]]:
    """Every file of a builder as one module, with the line each file starts after.

    Raises:
        ValueError: Two files define one top-level name, or a part defines an entry function.
    """
    body: list[ast.stmt] = []
    starts: list[tuple[int, str]] = []
    defined: dict[str, str] = {}
    offset = 0
    for rel, tree in sources.items():
        for name in _top_level_names(tree):
            if name in ENTRIES and rel != BUILDER_FILE:
                raise ValueError(
                    f"{rel} defines `{name}`, which belongs in {BUILDER_FILE}"
                )
            if defined.setdefault(name, rel) != rel:
                raise ValueError(f"{rel} and {defined[name]} both define `{name}`")
        shifted = ast.increment_lineno(copy.deepcopy(tree), offset)
        body += [
            node
            for node in shifted.body
            if not (isinstance(node, ast.ImportFrom) and node.level)
        ]
        starts.append((offset, rel))
        offset += max((node.end_lineno or 0 for node in tree.body), default=0)
    return ast.Module(body=body, type_ignores=[]), starts


def _top_level_names(tree: ast.Module) -> list[str]:
    """Each name a module defines at its top level, by `def`, `class` or assignment."""
    names = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.append(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names += [t.id for t in targets if isinstance(t, ast.Name)]
    return names


# DECIDED: a builder splits into a package of parts the render finds by path, not into
# files a `builder.py` loads at run time, because `refusals` must parse every file before any
# of it runs, and a file loaded at run time is never checked.
@contextmanager
def loaded(role_dir: Path, sources: Sources) -> Generator[dict[str, Any]]:
    """The namespace of `builder.py` once it has run, with its parts importable.

    The parts stay importable until the block exits, so a builder function may import one
    when called. Each module the block loaded is then dropped from `sys.modules`.

    Raises:
        ValueError: A file changes what the renderer shares, which `shared_changes` reads,
            so no caller runs such a builder without the check `refusals` runs.
        Exception: Whatever `builder.py` raises at its top level.
    """
    joined, _ = _joined(sources)
    changed = sorted(set(shared_changes(Bindings(joined), ENTRIES)))
    if changed:
        raise ValueError(
            "a builder must not change what the renderer runs, at these lines of its "
            "files joined in order: " + "; ".join(changed)
        )
    package = f"{PACKAGE}.{role_dir.name}"
    parts: dict[str, tuple[Path, ast.Module]] = {}
    for rel, tree in sources.items():
        if rel.startswith(f"{BUILDER_LIB}/"):
            parts[f"{package}.{BUILDER_LIB}.{Path(rel).stem}"] = (role_dir / rel, tree)
    _LOADING[package] = parts
    module: dict[str, Any] = {"__name__": f"{package}.builder", "__package__": package}
    sys.meta_path.insert(0, _FINDER)
    try:
        builder = compile(sources[BUILDER_FILE], str(role_dir / BUILDER_FILE), "exec")
        exec(builder, module)
        yield module
    finally:
        sys.meta_path.remove(_FINDER)
        del _LOADING[package]
        for name in [
            n
            for n in sys.modules
            if n in (PACKAGE, package) or n.startswith(f"{package}.")
        ]:
            del sys.modules[name]


class _Parts(importlib.abc.MetaPathFinder, importlib.abc.InspectLoader):
    """Imports the `builder_lib/` parts of each builder `loaded` holds open."""

    @override
    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        for package, parts in _LOADING.items():
            if fullname in (PACKAGE, package, f"{package}.{BUILDER_LIB}"):
                return ModuleSpec(fullname, self, is_package=True)
            if fullname in parts:
                return ModuleSpec(fullname, self, origin=str(parts[fullname][0]))
        return None

    @override
    def get_code(self, fullname: str) -> CodeType:
        for parts in _LOADING.values():
            if fullname in parts:
                path, tree = parts[fullname]
                return compile(tree, str(path), "exec")
        return compile("", fullname, "exec")

    @override
    def get_source(self, fullname: str) -> None:
        return None


# Each role package `loaded` holds open, mapped to its parts by module name.
_LOADING: dict[str, dict[str, tuple[Path, ast.Module]]] = {}
_FINDER = _Parts()
