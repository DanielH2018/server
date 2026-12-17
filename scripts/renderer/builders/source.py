"""A role builder's source files: parsed, and checked for secret uses as one module.

A builder is `builder.py`, plus any parts under `builder_lib/` that it and each other import
relatively (`from .builder_lib.grafana import grafana`). `refusals` reads every file as one
module, so a secret handed to a part's function is followed as one handed to the builder's
own. `isolation.run_builder` compiles each file from its parsed tree, so a render reads and
writes no bytecode cache in the role.
"""

import ast
import copy
import re
from collections.abc import Collection, Mapping
from pathlib import Path

from lib.repo_paths import BUILDER_FILE, builder_files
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
