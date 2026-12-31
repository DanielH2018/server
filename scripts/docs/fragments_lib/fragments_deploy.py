"""The doc fragment for the landing pages.

Each entry in `FRAGMENTS` builds one fragment the way `gen_doc_fragments.py` builds its own:
a reader that parses the tree statically, and a pure renderer from what it returned to
markdown. `gen_doc_fragments.FRAGMENTS` merges this table, prepends the provenance header and
writes the file, so a builder returns only `(body, sources)`.

The readers live here beside their renderers because no other module shares them. Nothing
imports the code a reader describes: the land verdict enums are read with `ast`, since importing
them would bootstrap `sys.path` and read the environment. The one import is `lib.exit_codes`, a
module of constants and a dataclass that `docs/reference/scripts.md` renders its own exit-code
tables from.
"""

import ast
from collections.abc import Callable
from pathlib import Path as _Path

from lib.docs_provenance import md_cell
from lib.exit_codes import contract
from lib.repo_paths import REPO

LAND_ENTRY_POINT = "scripts/deploy_tools/land.sh"
LAND_OUTCOME = "scripts/deploy_tools/land_lib/outcome.py"
EXIT_CODES = "scripts/lib/exit_codes.py"


def _code_list(items: list[str]) -> str:
    return ", ".join(f"`{item}`" for item in items)


# land.sh verdicts and exit codes


def enum_members(path: _Path, class_name: str) -> dict[str, str]:
    """A class's `NAME = "value"` string members, name to value, in declaration order.

    Args:
        path: the module holding the class.
        class_name: the `StrEnum` to read.

    Raises:
        KeyError: when the module has no such class, or the class has no string members.
    """
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            members = {
                target.id: stmt.value.value
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
                for target in stmt.targets
                if isinstance(target, ast.Name)
            }
            if members:
                return members
    raise KeyError(f"{path.name}: no class `{class_name}` with string members")


def _module_dict(tree: ast.Module, name: str) -> ast.Dict:
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and isinstance(node.value, ast.Dict)
        ):
            return node.value
    raise KeyError(f"no annotated dict `{name}`")


def land_next_rows(
    path: _Path, codes: dict[str, int]
) -> list[tuple[str, str, str, str]]:
    """`(verdict, cause or exit code, next, step)` for each row of `NEXT`, in its order.

    Args:
        path: `land_lib/outcome.py`, whose `NEXT`, `STEPS` and `HINTS` are read.
        codes: each exit code's constant name to its value, for a `NEXT` key that names one.
    """
    tree = ast.parse(path.read_text())
    members = {cls: enum_members(path, cls) for cls in ("Verdict", "Cause", "Next")}

    def word(node: ast.expr) -> str:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return members[node.value.id][node.attr]
        if isinstance(node, ast.Name):
            return f"exit {codes[node.id]}"
        assert isinstance(node, ast.Constant)
        return "" if node.value is None else str(node.value)

    def by_ending(name: str) -> dict[tuple[str, str], ast.expr]:
        table = _module_dict(tree, name)
        found = {}
        for key, value in zip(table.keys, table.values, strict=True):
            assert isinstance(key, ast.Tuple)
            verdict, when = (word(e) for e in key.elts)
            found[verdict, when] = value
        return found

    hints = _module_dict(tree, "HINTS")
    general = {
        word(k): ast.literal_eval(v)[1]
        for k, v in zip(hints.keys, hints.values, strict=True)
        if k is not None
    }
    steps = {key: ast.literal_eval(v) for key, v in by_ending("STEPS").items()}
    return [
        (*key, word(action), steps.get(key) or general[key[0]])
        for key, action in by_ending("NEXT").items()
    ]


def land_exit_codes() -> list[tuple[int, str, str]]:
    """`(value, name, meaning)` for each exit code `land.sh` declares, in code order."""
    codes = contract(LAND_ENTRY_POINT)
    if not codes:
        raise KeyError(f"{EXIT_CODES}: no contract for {LAND_ENTRY_POINT}")
    return [(c.value, c.const, f"{c.meaning} {c.remedy}".strip()) for c in codes]


def render_land_verdicts(
    codes: list[tuple[int, str, str]],
    next_rows: list[tuple[str, str, str, str]],
    causes: list[str],
) -> str:
    """Renders the table of results and next steps, the exit codes and the causes.

    Args:
        codes: `(value, name, meaning)` for each exit code.
        next_rows: `(verdict, cause or exit code, next, step)` for each result.
        causes: the reasons a landing's annotation can name beside its verdict.
    """
    lines = [
        "| `VERDICT:` | Cause or exit code | `next=` | What to do |",
        "|---|---|---|---|",
    ]
    for verdict, when, action, todo in next_rows:
        cause = f"`{when}`" if when else "any other"
        lines.append(f"| `{verdict}` | {cause} | `{action}` | {md_cell(todo)} |")
    lines += ["", "| Exit | Name | Meaning |", "|---|---|---|"]
    for value, name, meaning in codes:
        lines.append(f"| {value} | `{name}` | {md_cell(meaning)} |")
    lines += [
        "",
        f"The landing annotation names one of {len(causes)} causes beside a verdict: "
        f"{_code_list(causes)}.",
    ]
    return "\n".join(lines) + "\n"


def _land_verdicts() -> tuple[str, list[str]]:
    outcome = REPO / LAND_OUTCOME
    codes = land_exit_codes()
    return render_land_verdicts(
        codes,
        land_next_rows(outcome, {name: value for value, name, _ in codes}),
        list(enum_members(outcome, "Cause").values()),
    ), [EXIT_CODES, LAND_OUTCOME]


# name -> () -> (body, sources). The name is the file stem a page includes.
FRAGMENTS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "land-verdicts": _land_verdicts,
}
