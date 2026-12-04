"""The tag-kind census row: a per-tag kind's suffix is spelled only in `lib/tag_kinds.py`.

The row sits in its own module because `test_census_rows_python.py`, which imports it into
`ROWS`, is at the cap for a test module.
"""

import re

from _row_table import Census, Subject, lines_matching, tracked

SELF = "tests/repo/_tag_kind_suffix_row.py"
OWNER = "scripts/lib/tag_kinds.py"

SUFFIX_LITERAL = re.compile(
    r"""["']-(?:deferred|snapshot|prepull|precheck|verify)["']"""
)

TAG_KIND_SUFFIXES_ARE_OWNED = Census(
    name="tag-kind-suffixes-come-from-tag-kinds",
    reason=(
        "Each per-tag Kustomization kind is one `TagKind` in `scripts/lib/tag_kinds.py`, "
        'which imports the stdlib alone so every caller can reach it. A bare `"-verify"` '
        "elsewhere is a second copy that drifts when a kind changes: read `VERIFY.suffix`, "
        "`VERIFY.name(tag)` or `split_kind(name)` instead."
    ),
    files=lambda: [rel for rel in tracked("*.py") if rel not in (SELF, OWNER)],
    offence=lines_matching(SUFFIX_LITERAL),
    red=(
        Subject("a.py", 'return applier.endswith("-verify")\n'),
        Subject("b.py", "SUFFIXES = ('-deferred', '-snapshot')\n"),
    ),
    green=(
        Subject("a.py", "return split_kind(applier)[1] is VERIFY\n"),
        Subject("b.py", 'names = ["sonarr-verify", f"{tag}-deferred"]\n'),
    ),
    min_matches=100,
    must_find=frozenset({"scripts/diagnostics/probe_lib/flux.py"}),
    allow={
        "scripts/renderer/job_files/flux_soak.py": (
            "a Job file staged beside its siblings with no copy of tag_kinds.py (#11449); "
            "test_flux_soak_scope.py pins its RESERVED_SUFFIXES to TAG_KINDS"
        ),
    },
)
