"""The promote-names census row: a reader of promote's state takes its names from `forge_state`.

The row sits in its own module because `test_census_rows_layout.py`, which imports it into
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
    files=lambda: [
        rel
        for rel in tracked(
            "scripts/deploy_tools/*.py",
            "scripts/diagnostics/*.py",
            "k8s/roles/monitor-bridge/files/*.py",
        )
        if "/tests/" not in rel and rel != OWNER
    ],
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
