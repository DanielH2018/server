"""The census row that keeps a pod script's imports the one list of what ships beside it."""

import re

from _row_table import Census, Subject, tracked

_BY_HAND = re.compile(r"""\b(?:repo|role)_file\(\s*ctx,\s*f?["']([^"']+\.py)["']""")

BUILDERS_SHIP_PYTHON_BY_ITS_IMPORTS = Census(
    name="builders-ship-python-by-its-imports",
    reason=(
        "A builder that reads a Python file by name keeps a second list of what the script "
        "imports, and the pod dies at import when the two differ. Ship the script with "
        "`renderer.builders.payload.role_scripts`, which reads the list from its imports."
    ),
    files=lambda: tracked("k8s/roles/*/builder.py", "k8s/roles/*/builder_lib/*.py"),
    offence=lambda s: [f"reads {path} by name" for path in _BY_HAND.findall(s.text)],
    red=(
        Subject("a.py", 'role_file(ctx, "files/x.py") + "\\n"\n'),
        Subject("b.py", 'repo_file(\n    ctx, "scripts/renderer/job_files/x.py"\n)\n'),
    ),
    green=(
        Subject("a.py", 'role_scripts(ctx, "files/x.py")\n'),
        Subject("b.py", 'role_file(ctx, "files/netns-reset.sh")\n'),
    ),
    min_matches=60,
    must_find=frozenset(
        {
            "k8s/roles/crowdsec/builder_lib/jobs.py",
            "k8s/roles/failed-pod-reaper/builder.py",
        }
    ),
    allow={
        "k8s/roles/karakeep/builder.py": (
            "the time-tagger imports packages its own image installs"
        ),
        "k8s/roles/crowdsec/builder_lib/jobs.py": (
            "check_exporter.py mounts under lib/, from a ConfigMap of its own"
        ),
    },
)
