"""The census row that holds a writable root filesystem to its stated reason.

It reads the templates and the Python builders, the two kinds of source that write the key.
`test_census_rows_roles.py` runs it with its own rows, from a module of its own so that file
stays under its module-length cap.
"""

import re

from _row_table import Census, Subject, lines_matching, tracked

# ── A writable root filesystem renders only beside its reason ───────────────────────────

_ROOT_FILESYSTEM = re.compile(r"readOnlyRootFilesystem[\"']?\s*:")
_LITERAL_WRITABLE_ROOT = re.compile(
    r"readOnlyRootFilesystem[\"']?\s*:\s*(false|False)\b"
)


def _writers() -> list[str]:
    """Each template and builder module but the two that own the key."""
    return [
        rel
        for rel in tracked(
            "k8s/roles/*/templates/*.j2",
            "k8s/templates/*.j2",
            "k8s/roles/*/builder.py",
            "k8s/roles/*/builder_lib/*.py",
            "scripts/renderer/builders/*.py",
            "scripts/renderer/renderer_lib/*.py",
        )
        if rel
        not in {
            "k8s/templates/security-context.yml.j2",
            "scripts/renderer/builders/workload.py",
        }
    ]


_WRITABLE_ROOT_STATES_ITS_REASON = Census(
    name="writable-root-states-its-reason",
    reason=(
        "`workload.root_filesystem()` and the `hardened_security_context` macro write "
        "`readOnlyRootFilesystem: false` only when given `writable_root`, a reason of two or "
        "more words. The rendered row `every-container-states-its-root-filesystem` refuses a "
        "container that omits the key, so a literal `false` written by hand is the one way "
        "left to a writable root with no reason. A value computed in a variable is not read."
    ),
    files=_writers,
    offence=lines_matching(_LITERAL_WRITABLE_ROOT),
    red=(
        Subject(
            "a.yaml.j2",
            "          securityContext:\n            readOnlyRootFilesystem: false\n",
        ),
        Subject(
            "builder.py", 'c = {"privileged": True, "readOnlyRootFilesystem": False}\n'
        ),
    ),
    green=(
        Subject(
            "a.yaml.j2",
            "          securityContext:\n            readOnlyRootFilesystem: true\n",
        ),
        Subject(
            "builder.py",
            'c = {"privileged": True, **workload.root_filesystem("cron edits its crontab")}\n',
        ),
    ),
    count=lambda s: len(_ROOT_FILESYSTEM.findall(s.text)),
    must_find=frozenset(
        {"scripts/renderer/builders/crowdsec.py", "k8s/roles/loki-homelab/builder.py"}
    ),
)

TEMPLATE_MACRO_ROWS = (_WRITABLE_ROOT_STATES_ITS_REASON,)
