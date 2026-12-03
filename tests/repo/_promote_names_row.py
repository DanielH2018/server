"""The promote-state census rows: a reader of promote's state goes through `forge_state`.

One row refuses a restated name, the other a DEPLOY_HOLD value compared against a bare `none`.
The rows sit in their own module because `test_census_rows_layout.py`, which imports it into
`ROWS`, is near the cap for a test module.
"""

import ast

from _row_table import Census, Subject, tracked
from deploy_tools import forge_state

OWNER = "scripts/deploy_tools/forge_state.py"

# The names whose value means promote's state and nothing else. REPOSITORY and REGISTRY are left
# out: other tools name the same repository and registry for reasons of their own.
_OWNED = frozenset(
    {
        forge_state.HOLD_VARIABLE,
        forge_state.DIGEST_VARIABLE,
        forge_state.ARTIFACT,
        forge_state.REVISION_ANNOTATION,
    }
)


# A module that names one of these reads DEPLOY_HOLD's value.
_HOLD_TERMS = ("HOLD_VARIABLE", "DEPLOY_HOLD", "deploy_hold")


def _reader_modules() -> list[str]:
    return [
        rel
        for rel in tracked(
            "scripts/deploy_tools/*.py",
            "scripts/diagnostics/*.py",
            "k8s/roles/monitor-bridge/files/*.py",
        )
        if "/tests/" not in rel and rel != OWNER
    ]


def _is_no_hold(node: ast.AST) -> bool:
    """`"none"` itself, or a tuple, list or set literal holding it."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return any(_is_no_hold(e) for e in node.elts)
    return isinstance(node, ast.Constant) and node.value == forge_state.NO_HOLD


def _bare_hold_compares(subject: Subject) -> list[str]:
    """Each comparison against `"none"` in a module that reads DEPLOY_HOLD."""
    if not any(term in subject.text for term in _HOLD_TERMS):
        return []
    try:
        tree = ast.parse(subject.text)
    except SyntaxError:
        return []
    return [
        f"line {node.lineno}: compares against {forge_state.NO_HOLD!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        and any(_is_no_hold(side) for side in (node.left, *node.comparators))
    ]


def _restated_names(subject: Subject) -> list[str]:
    """Each assignment of a string literal that one of `forge_state`'s names holds."""
    if not any(value in subject.text for value in _OWNED):
        return []
    try:
        tree = ast.parse(subject.text)
    except SyntaxError:
        return []
    return [
        f"line {node.lineno}: {node.value.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and isinstance(node.value, ast.Constant)
        and node.value.value in _OWNED
    ]


PROMOTE_NAMES_COME_FROM_FORGE_STATE = Census(
    name="promote-names-come-from-forge-state",
    reason=(
        "promote.py, the landing's pin gate, `probe.py landing` and monitor-bridge's "
        "deploy-pipeline exporter all read promote's state from GitHub and GHCR. A reader that "
        "restates DEPLOY_HOLD, PROD_DIGEST, the artifact or the revision annotation as its own "
        "literal reads the old name after promote renames one. Import it from "
        "`deploy_tools.forge_state`, which monitor-bridge's pod ships too."
    ),
    files=_reader_modules,
    offence=_restated_names,
    red=(
        Subject("a.py", 'HOLD_VARIABLE = "DEPLOY_HOLD"\n'),
        Subject("b.py", 'KEY: str = "org.opencontainers.image.revision"\n'),
    ),
    green=(
        Subject("a.py", "HOLD_VARIABLE = forge_state.HOLD_VARIABLE\n"),
        Subject("b.py", 'print("DEPLOY_HOLD holds promotion")\n'),
    ),
    min_matches=100,
    must_find=frozenset(
        {
            "k8s/roles/monitor-bridge/files/deploy_pipeline.py",
            "scripts/diagnostics/probe_lib/promote_state.py",
            "scripts/deploy_tools/land_lib/pin_reads.py",
        }
    ),
)

HOLD_IS_READ_THROUGH_PARSE_HOLD = Census(
    name="hold-is-read-through-parse-hold",
    reason=(
        "`promote.py decide` promotes only while DEPLOY_HOLD reads `none`, and stops on an "
        "absent or empty value as an error. A reader that compares the value against its own "
        "`none` decides that case for itself: four readers once read an empty hold four ways. "
        "Parse it with `forge_state.parse_hold` and read `clear` or `reason`."
    ),
    files=_reader_modules,
    offence=_bare_hold_compares,
    red=(
        Subject(
            "a.py",
            'hold = github.variable(HOLD_VARIABLE)\nif hold and hold != "none":\n    pass\n',
        ),
        Subject("b.py", 'if deploy_hold not in (None, "", "none"):\n    pass\n'),
    ),
    green=(
        Subject("a.py", "if forge_state.parse_hold(reads.hold()).reason:\n    pass\n"),
        Subject("b.py", 'if mode not in (None, "none"):\n    pass\n'),
    ),
    min_matches=100,
    must_find=frozenset(
        {
            "scripts/deploy_tools/promote_lib/wait.py",
            "scripts/deploy_tools/promote_lib/reset.py",
            "scripts/diagnostics/probe_lib/landing_blockers.py",
        }
    ),
)

PROMOTE_STATE_ROWS = (
    PROMOTE_NAMES_COME_FROM_FORGE_STATE,
    HOLD_IS_READ_THROUGH_PARSE_HOLD,
)
