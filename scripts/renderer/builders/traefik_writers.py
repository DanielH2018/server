"""Which role builders write a Traefik object, read from their syntax without running them.

`scripts/renderer/template_filters/toposort.py` gives such a role its traefik edge. It derives
the order before the renderer renders a tag, so it reads the builder's source, not its output.
`tests/deploy/test_k8s_toposort.py::test_the_derived_traefik_edge_agrees_with_the_render` holds
this reading to the render.
"""

import ast
import functools
from collections.abc import Collection, Sequence
from pathlib import Path

LIBRARY = Path(__file__).parent


def _names_called(node: ast.AST) -> set[str]:
    """The name of each function `node` calls: `f` for `f(...)` and `mod.f(...)` alike."""
    names = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            if isinstance(call.func, ast.Name):
                names.add(call.func.id)
            elif isinstance(call.func, ast.Attribute):
                names.add(call.func.attr)
    return names


def _spells_traefik_api(node: ast.AST) -> bool:
    return any(
        isinstance(c, ast.Constant)
        and isinstance(c.value, str)
        and c.value.startswith("traefik.io/")
        for c in ast.walk(node)
    )


def traefik_writers(library_sources: Sequence[str]) -> frozenset[str]:
    """Each builder-library function that returns a Traefik object, directly or by a call.

    Args:
        library_sources: The source of each module under `scripts/renderer/builders/`.
    """
    calls: dict[str, set[str]] = {}
    writers = set()
    for source in library_sources:
        for fn in ast.parse(source).body:
            if isinstance(fn, ast.FunctionDef):
                calls[fn.name] = _names_called(fn)
                if _spells_traefik_api(fn):
                    writers.add(fn.name)
    grown = True
    while grown:
        more = {name for name, called in calls.items() if called & writers}
        grown = not more <= writers
        writers |= more
    return frozenset(writers)


# Keyed on the source text: one bundle render orders the services about 95 times.
@functools.cache
def _syntax(source: str) -> tuple[bool, frozenset[str]]:
    """Whether `source` spells a `traefik.io/` apiVersion, and the name of each function it calls."""
    tree = ast.parse(source)
    return _spells_traefik_api(tree), frozenset(_names_called(tree))


def writes_traefik_crd(source: str, writers: Collection[str]) -> bool:
    """Whether a builder's `source` spells a `traefik.io/` apiVersion or calls one of `writers`."""
    spells, called = _syntax(source)
    return spells or not called.isdisjoint(writers)


@functools.cache
def _library_writers() -> frozenset[str]:
    return traefik_writers([p.read_text() for p in sorted(LIBRARY.glob("*.py"))])


def builder_writes_traefik_crd(builder: Sequence[Path]) -> bool:
    """Whether the role builder whose files are `builder` writes a traefik.io object."""
    return any(writes_traefik_crd(p.read_text(), _library_writers()) for p in builder)
