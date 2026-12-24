"""type_check.py's import graph leaves out no import `ast` finds and no file that depends on one.

A missed import is a type error a commit does not report, so each property has a slower oracle:
`ast` for the names, and a search from every file for the ones a change reaches.

Run: uv run pytest scripts/dev/tests/ci/test_type_check_properties.py
"""

import ast

from dev import type_check
from hypothesis import given
from hypothesis import strategies as st

_NAMES = st.sampled_from(["a", "b", "pkg", "mod_1"])
_DOTTED = st.lists(_NAMES, min_size=1, max_size=3).map(".".join)
_ALIASED = st.builds(
    lambda name, alias: f"{name} as {alias}" if alias else name,
    _NAMES,
    st.none() | _NAMES,
)
_SPACE = st.sampled_from([" ", "  ", "\t"])


@st.composite
def _import_lines(draw) -> str:
    gap = draw(_SPACE)
    indent = draw(st.sampled_from(["", "if True:\n    ", "x = 1; "]))
    if draw(st.booleans()):
        modules = draw(st.lists(_DOTTED, min_size=1, max_size=3))
        aliased = [f"{m} as z" if draw(st.booleans()) else m for m in modules]
        return f"{indent}import{gap}{', '.join(aliased)}\n"
    dots = draw(st.integers(0, 2)) * "."
    module = dots + draw(_DOTTED if not dots else st.just("") | _DOTTED)
    names = draw(st.lists(_ALIASED, min_size=1, max_size=3))
    listed = draw(
        st.sampled_from(
            [
                ", ".join(names),
                f"({', '.join(names)})",
                "(\n    " + ",  # why (this)\n    ".join(names) + ",\n)",
                ", \\\n    ".join(names),
            ]
        )
    )
    return f"{indent}from{gap}{module}{gap}import {listed}\n"


def _by_ast(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            stem = "." * node.level + (node.module or "")
            joint = "." if node.module else ""
            names |= {stem, *(f"{stem}{joint}{alias.name}" for alias in node.names)}
    return names


@given(st.lists(_import_lines(), min_size=1, max_size=4).map("".join))
def test_every_name_an_import_statement_gives_is_found(source):
    assert _by_ast(source) <= type_check.imported_names(source)


_FILES = ["a.py", "b.py", "lib/c.py", "lib/d.py", "lib/sub/e.py", "lib/sub/__init__.py"]
_IMPORTS = {
    "a.py": "import a\n",
    "b.py": "from b import x\n",
    "lib/c.py": "import c\n",
    "lib/d.py": "from lib import d\n",
    "lib/sub/e.py": "from lib.sub.e import x\n",
    "lib/sub/__init__.py": "from lib.sub import x\n",
}
_GRAPHS = st.dictionaries(
    st.sampled_from(_FILES), st.sets(st.sampled_from(_FILES)), min_size=len(_FILES)
)


def _reaches(start: str, graph: dict[str, set[str]], targets: set[str]) -> bool:
    seen, todo = set(), [start]
    while todo:
        if (path := todo.pop()) not in seen:
            seen.add(path)
            todo += graph[path]
    return bool(seen & targets)


@given(_GRAPHS, st.sets(st.sampled_from(_FILES), min_size=1))
def test_a_file_is_affected_exactly_when_its_imports_lead_to_a_change(graph, changed):
    sources = {
        path: "".join(_IMPORTS[target] for target in sorted(targets))
        for path, targets in graph.items()
    }
    # `import lib.sub.e` also runs `lib/sub/__init__.py`.
    for targets in graph.values():
        if "lib/sub/e.py" in targets:
            targets.add("lib/sub/__init__.py")
    expected = {path for path in _FILES if _reaches(path, graph, changed)}
    assert type_check.affected(changed, sources, ["", "lib"]) == expected


_PLACES = st.lists(_NAMES, max_size=3).map("/".join)


@given(_PLACES, _NAMES)
def test_a_module_beside_a_parent_directory_is_found(directory, name):
    """Pyright tries an absolute import in the file's directory and each one above it."""
    parts = directory.split("/") if directory else []
    importer = "/".join([*parts, "importer.py"])
    for depth in range(len(parts) + 1):
        target = "/".join([*parts[:depth], f"{name}.py"])
        found = type_check.importers({importer: f"import {name}\n"}, [target], [])
        assert found == {target: {importer}}
