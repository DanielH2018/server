"""Doc fragments for the deploy, landing and issue-claiming pages.

Each entry in `FRAGMENTS` builds one fragment the way `gen_doc_fragments.py` builds its own:
a reader that parses the tree statically, and a pure renderer from what it returned to
markdown. `gen_doc_fragments.FRAGMENTS` merges this table, prepends the provenance header and
writes the file, so a builder returns only `(body, sources)`.

The readers live here beside their renderers because no other module shares them. Nothing
imports the code a reader describes: the land verdict enums, the findings CLI and the tree-lock
holders are read with `ast` and `re`, since importing them would bootstrap `sys.path` and read
the environment. The one import is `lib.exit_codes`, a module of constants and a dataclass that
`docs/reference/scripts.md` already renders its own exit-code tables from.
"""

import ast
import re
from collections.abc import Callable
from pathlib import Path as _Path

from lib.docs_provenance import md_cell
from lib.exit_codes import contract
from lib.repo_paths import REPO

LAND_ENTRY_POINT = "scripts/deploy_tools/land.sh"
LAND_OUTCOME = "scripts/deploy_tools/land_lib/outcome.py"
EXIT_CODES = "scripts/lib/exit_codes.py"

HOST_COMPONENTS = "hosts/components"

ISSUE_MODEL = "scripts/dev/findings_lib/issue_model.py"
FINDINGS_LIB = "scripts/dev/findings_lib"

_UNIT_LOCK = re.compile(
    r"^ExecStart=.*\bflock\b.*\{\{\s*server_git_tree_lock\s*\}\}", re.M
)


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
    """`(verdict, cause or exit code, next, waits on)` for each row of `NEXT`, in its order.

    Args:
        path: `land_lib/outcome.py`, whose `NEXT` and `NEXT_LABELS` are read.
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

    labels_node = _module_dict(tree, "NEXT_LABELS")
    labels = {
        word(k): ast.literal_eval(v)
        for k, v in zip(labels_node.keys, labels_node.values, strict=True)
        if k is not None
    }
    rows = []
    table = _module_dict(tree, "NEXT")
    for key, value in zip(table.keys, table.values, strict=True):
        assert isinstance(key, ast.Tuple)
        verdict, when = (word(e) for e in key.elts)
        action = word(value)
        rows.append((verdict, when, action, labels[action]))
    return rows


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
        next_rows: `(verdict, cause or exit code, next, waits on)` for each result.
        causes: the reasons a landing's annotation can name beside its verdict.
    """
    lines = [
        "| `VERDICT:` | Cause or exit code | `next=` | What the change waits on |",
        "|---|---|---|---|",
    ]
    for verdict, when, action, waits in next_rows:
        cause = f"`{when}`" if when else "any other"
        lines.append(f"| `{verdict}` | {cause} | `{action}` | {md_cell(waits)} |")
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


# Who holds the git-tree lock


def tree_lock_holders(repo: _Path = REPO) -> list[dict[str, str]]:
    """Every job that takes the git-tree lock, derived from the templates that do.

    A holder is a systemd unit whose `ExecStart` wraps `flock` around `server_git_tree_lock`.
    Holders are found by pattern, so a new one joins the list without an edit here.

    Args:
        repo: the tree root, a parameter so a test can hand in a fixture tree.

    Returns:
        One dict per holder with `job`, `how` and `source` (a path relative to `repo`), by
        unit path.
    """
    holders = []
    for unit in sorted((repo / HOST_COMPONENTS).glob("*/units/*.service.j2")):
        if _UNIT_LOCK.search(unit.read_text()):
            holders.append(
                {
                    "job": unit.name.removesuffix(".j2"),
                    "how": "`flock` around its whole `ExecStart`",
                    "source": unit.relative_to(repo).as_posix(),
                }
            )
    return holders


def render_tree_lock_holders(holders: list[dict[str, str]]) -> str:
    """Renders the table of jobs that take `/var/lock/server-git-tree.lock`.

    Args:
        holders: dicts with `job`, `how` and `source`, as `tree_lock_holders` returns them.
    """
    lines = ["| Holder | How it takes the lock | Source |", "|---|---|---|"]
    for h in holders:
        lines.append(f"| `{h['job']}` | {h['how']} | `{h['source']}` |")
    return "\n".join(lines) + "\n"


def _tree_lock_holders() -> tuple[str, list[str]]:
    holders = tree_lock_holders()
    return render_tree_lock_holders(holders), sorted({h["source"] for h in holders})


# The findings CLI


def _text(node: ast.expr, env: dict[str, str]) -> str:
    """A string constant or an f-string over names in `env`, evaluated without `eval`."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for piece in node.values:
            if isinstance(piece, ast.Constant):
                parts.append(str(piece.value))
            elif isinstance(piece, ast.FormattedValue) and isinstance(
                piece.value, ast.Name
            ):
                parts.append(env[piece.value.id])
            else:
                raise ValueError(f"unsupported f-string part: {ast.dump(piece)}")
        return "".join(parts)
    raise ValueError(f"not a string literal: {ast.dump(node)}")


def findings_labels(path: _Path) -> list[tuple[str, str, str]]:
    """`(name, colour, description)` for every label `findings.py sync-labels` creates.

    Read from the `LABELS` literal without importing the module.

    Raises:
        KeyError: when `LABELS` is missing.
    """
    for node in ast.parse(path.read_text()).body:
        if (
            isinstance(node, ast.AnnAssign)
            and getattr(node.target, "id", "") == "LABELS"
        ):
            assert isinstance(node.value, ast.Dict)
            labels = []
            for key, value in zip(node.value.keys, node.value.values, strict=True):
                assert key is not None, "LABELS holds a ** unpack"
                colour, description = ast.literal_eval(value)
                labels.append((ast.literal_eval(key), colour, description))
            return labels
    raise KeyError(f"{path.name}: no `LABELS` dict")


def render_findings_labels(labels: list[tuple[str, str, str]]) -> str:
    """Renders the label table.

    Args:
        labels: `(name, colour, description)` rows.
    """
    lines = ["| Label | Colour | Meaning |", "|---|---|---|"]
    for name, colour, description in labels:
        lines.append(f"| `{name}` | `#{colour}` | {md_cell(description)} |")
    return "\n".join(lines) + "\n"


def findings_subcommands(lib_dir: _Path) -> list[tuple[str, str]]:
    """`(name, help)` for each entry of `command_table.py:SUBCOMMANDS`, in its order.

    Each entry is `<module>.<CONSTANT>`, and the reader takes the name and help from the
    `Subcommand(...)` call that module assigns to the constant.
    """
    table = ast.parse((lib_dir / "command_table.py").read_text())
    entries = next(
        node.value
        for node in table.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "SUBCOMMANDS"
    )
    assert isinstance(entries, ast.Tuple)
    rows = []
    for entry in entries.elts:
        assert isinstance(entry, ast.Attribute) and isinstance(entry.value, ast.Name)
        module = ast.parse((lib_dir / f"{entry.value.id}.py").read_text())
        call = next(
            node.value
            for node in module.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == entry.attr
        )
        assert isinstance(call, ast.Call)
        keywords = {k.arg: k.value for k in call.keywords}
        rows.append((ast.literal_eval(keywords["name"]), _text(keywords["help"], {})))
    return rows


def render_findings_subcommands(rows: list[tuple[str, str]]) -> str:
    """Renders the subcommand table.

    Args:
        rows: `(name, help)` for each subcommand.
    """
    lines = ["| Subcommand | What it does |", "|---|---|"]
    for name, help_text in rows:
        lines.append(f"| `{name}` | {md_cell(help_text)} |")
    return "\n".join(lines) + "\n"


def _findings_labels() -> tuple[str, list[str]]:
    return render_findings_labels(findings_labels(REPO / ISSUE_MODEL)), [ISSUE_MODEL]


def _findings_subcommands() -> tuple[str, list[str]]:
    rows = findings_subcommands(REPO / FINDINGS_LIB)
    return render_findings_subcommands(rows), [f"{FINDINGS_LIB}/*.py"]


# name -> () -> (body, sources). The name is the file stem a page includes.
FRAGMENTS: dict[str, Callable[[], tuple[str, list[str]]]] = {
    "land-verdicts": _land_verdicts,
    "tree-lock-holders": _tree_lock_holders,
    "findings-labels": _findings_labels,
    "findings-subcommands": _findings_subcommands,
}
