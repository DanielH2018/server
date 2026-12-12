"""No module whose function results a builder owns hands out an object the module keeps.

`secret_state.owns_results` names the modules whose public functions a builder may treat as
returning new objects, so a builder may change what one returns. That holds only while no
function of such a module returns, embeds or defaults to a module-level dict, list or set
without `copy.deepcopy`, and no cached function returns anything mutable. A read that hands
out only keys, a set's members, a count or a test is safe. So is a shallow copy or a read of
an item, when every item is a constant: a literal, a tuple of literals, a slice, or a name
bound to a literal here or in the module it is imported from.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_state_library.py
"""

import ast
from collections.abc import Iterator, Mapping

from lib.repo_paths import REPO
from renderer.builders.secret_imports import imported_path, imports
from renderer.builders.secret_state import LIBRARY, owns_results

SCRIPTS = REPO / "scripts"
# Each kept an object of its module in what it returned, until each copied it.
KNOWN_KEEPERS = frozenset(
    {
        "renderer.renderer_lib.digest_job",
        "renderer.builders.route_copies",
        "renderer.builders.servarr",
    }
)
_MUTABLE = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
_BUILDERS = {"dict": ast.Dict, "list": ast.List, "set": ast.Set}
# Each hands out the members it iterates, in a new container.
_ITERATORS = {"sorted", "set", "frozenset", "tuple", "list"}
_CACHES = {"cache", "lru_cache"}
_IMMUTABLE = {"frozenset", "str", "int", "float", "bool", "bytes", "tuple"}


def owned_modules() -> dict[str, str]:
    """Each module whose results a builder owns, mapped to its source."""
    packages = ["renderer/builders", "renderer/template_filters"]
    names = [
        f"{package.replace('/', '.')}.{path.stem}"
        for package in packages
        for path in sorted((SCRIPTS / package).glob("*.py"))
    ]
    return {
        name: (SCRIPTS / f"{name.replace('.', '/')}.py").read_text()
        for name in [*names, *sorted(LIBRARY)]
        if owns_results(name)
    }


def kept(source: str) -> list[str]:
    """Each place a function of `source` hands out an object its module keeps."""
    tree = ast.parse(source)
    parent = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    mutable = _module_mutables(tree)
    found = set()
    for function in ast.walk(tree):
        if not isinstance(
            function, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
        ):
            continue
        if not isinstance(function, ast.Lambda) and _cached_mutable(function):
            found.add(f"line {function.lineno}: {function.name} caches what it returns")
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Name)
                and isinstance(node.ctx, ast.Load)
                and node.id in mutable
                and not _copied(node, parent, *mutable[node.id])
            ):
                found.add(f"line {node.lineno}: {node.id} is handed out uncopied")
    return sorted(found)


def _module_mutables(tree: ast.Module) -> dict[str, tuple[type[ast.expr], bool]]:
    """Each module-level dict, list or set, mapped to its display type and whether it is flat."""
    constants = _constants(tree)
    mutable = {}
    for statement in tree.body:
        if not isinstance(statement, ast.Assign | ast.AnnAssign):
            continue
        value = statement.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            shape = _BUILDERS.get(value.func.id)
        else:
            shape = type(value) if isinstance(value, _MUTABLE) else None
        if shape is None or value is None:
            continue
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
        )
        for target in targets:
            if isinstance(target, ast.Name):
                mutable[target.id] = (shape, _flat(value, tree, constants))
    return mutable


def _constants(tree: ast.Module) -> set[str]:
    """Each module-level name `tree` binds to a literal and nothing else."""
    bound: dict[str, bool] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign | ast.AnnAssign):
            targets = (
                statement.targets
                if isinstance(statement, ast.Assign)
                else [statement.target]
            )
            for target in targets:
                if isinstance(target, ast.Name):
                    literal = isinstance(statement.value, ast.Constant)
                    bound[target.id] = bound.get(target.id, True) and literal
    return {name for name, literal in bound.items() if literal}


def _flat(value: ast.expr, tree: ast.Module, constants: set[str]) -> bool:
    """Whether every item of the display `value` is a constant."""
    if isinstance(value, ast.Dict):
        items = value.values if None not in value.keys else [value]
    elif isinstance(value, ast.List | ast.Set):
        items = value.elts
    else:
        return False
    return all(_constant(item, tree, constants) for item in items)


def _constant(node: ast.expr, tree: ast.Module, constants: set[str]) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return isinstance(node.operand, ast.Constant)
    if isinstance(node, ast.Tuple):
        return all(_constant(e, tree, constants) for e in node.elts)
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "slice":
        return all(_constant(a, tree, constants) for a in node.args)
    if isinstance(node, ast.Name) and node.id in constants:
        return True
    path = imported_path(node, imports(tree)) or ""
    module, _, name = path.rpartition(".")
    source = SCRIPTS / f"{module.replace('.', '/')}.py"
    return source.is_file() and name in _constants(ast.parse(source.read_text()))


def _copied(
    node: ast.expr,
    parent: Mapping[ast.AST, ast.AST],
    shape: type[ast.expr],
    flat: bool,
) -> bool:
    """Whether reading `node` there hands out a copy, a constant, keys or nothing."""
    child, holder = node, parent[node]
    while isinstance(holder, ast.BoolOp | ast.IfExp):
        child, holder = holder, parent[holder]
    # Iterating a dict yields its keys and a set its members, which are hashable.
    members = shape is not ast.List or flat
    if isinstance(holder, ast.Compare):
        return True
    if isinstance(holder, ast.Call) and child in holder.args:
        function = holder.func
        if isinstance(function, ast.Attribute) and function.attr == "deepcopy":
            return True
        name = function.id if isinstance(function, ast.Name) else ""
        return (
            name == "len"
            or (name in _ITERATORS and members)
            or (flat and name == "dict")
        )
    if isinstance(holder, ast.Starred):
        return members
    if isinstance(holder, ast.Attribute):
        return holder.attr == "keys" or flat or shape is ast.Set
    if isinstance(holder, ast.BinOp):
        return shape is ast.Set or flat
    if isinstance(holder, ast.Dict) and child in holder.values:
        return flat and holder.keys[holder.values.index(child)] is None
    return flat and isinstance(holder, ast.Subscript)


def _cached_mutable(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether `function` is cached and returns anything but an immutable value."""
    names = {
        _name(d.func if isinstance(d, ast.Call) else d) for d in function.decorator_list
    }
    returned = function.returns
    root = returned.value if isinstance(returned, ast.Subscript) else returned
    return bool(names & _CACHES) and _name(root) not in _IMMUTABLE


def _name(node: ast.expr | None) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _keepers() -> Iterator[tuple[str, list[str]]]:
    for name, source in owned_modules().items():
        if found := kept(source):
            yield name, found


def test_no_module_whose_results_a_builder_owns_hands_out_its_own_object():
    modules = owned_modules()

    assert KNOWN_KEEPERS <= modules.keys()
    assert dict(_keepers()) == {}


PLANTED = """import copy
import functools
TABLE = {"a": {"b": 1}}
FLAT = {"a": 1}
ROWS = [1, 2]
def returned():
    return TABLE
def embedded():
    return {"t": TABLE}
def defaulted(t=TABLE):
    return t
def nested():
    return TABLE["a"]
def spread():
    return {**TABLE}
@functools.cache
def cached() -> dict:
    return {}
"""
CLEAN = """import copy
import functools
TABLE = {"a": {"b": 1}}
FLAT = {"a": 1}
ROWS = [1, 2]
def deep():
    return copy.deepcopy(TABLE)
def deep_default(t=None):
    return copy.deepcopy(t or TABLE)
def flat_copy():
    return {**FLAT, "b": dict(FLAT), "c": [*ROWS], "d": FLAT["a"]}
def member(k):
    return k in TABLE and len(TABLE)
@functools.cache
def cached() -> frozenset[str]:
    return frozenset()
"""


def test_a_module_that_hands_out_its_own_object_is_flagged():
    assert kept(PLANTED) == [
        "line 10: TABLE is handed out uncopied",
        "line 13: TABLE is handed out uncopied",
        "line 15: TABLE is handed out uncopied",
        "line 17: cached caches what it returns",
        "line 7: TABLE is handed out uncopied",
        "line 9: TABLE is handed out uncopied",
    ]


def test_a_module_that_hands_out_copies_is_clean():
    assert kept(CLEAN) == []
