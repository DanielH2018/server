"""The k8s files another k8s role embeds, mapped to the roles that read them.

A template or a role default names one with `role_file('<path>', role='<role>')`, and a
builder reads one with `role_file(ctx, "<path>", role="<role>")`, or `role_scripts` for a script.

`scripts/secrets_mgmt/consumers.py` asks this of the whole tree, so a secret a reader renders
out of another role's file credits that reader too. `narrow_lib/secret_keys.py` asks it of a
checkout to narrow a secrets change.
"""

import re
from collections.abc import Iterator
from pathlib import Path

from lib.repo_paths import builder_files

# A path built from a variable is not matched.
_CROSS_ROLE_FILE = re.compile(
    r"""role_(?:file|scripts)\(\s*(?:ctx\s*,\s*)?['"]([^'"]+)['"]\s*,\s*role\s*=\s*['"]([^'"]+)['"]\s*,?\s*\)"""
)


def embedding_sources(role_dir: Path) -> Iterator[Path]:
    """Each file of the role at `role_dir` that can embed a file: its templates and its builder."""
    yield from role_dir.glob("templates/**/*.j2")
    yield from builder_files(role_dir)


def cross_role_files(text: str) -> list[str]:
    """Each other role's file `text` names through `role_file` or `role_scripts`, as `k8s/roles/<role>/<path>`."""
    return [f"k8s/roles/{role}/{path}" for path, role in _CROSS_ROLE_FILE.findall(text)]


def k8s_lookup_map(repo_root: Path | str) -> dict[str, set[str]]:
    """Every k8s file another role embeds, from `roles/`, mapped to the roles reading it.

    A role reading its own file is left out.
    """
    k8s = Path(repo_root) / "k8s" / "roles"
    found: dict[str, set[str]] = {}
    if not k8s.is_dir():
        return found
    for role in sorted(k8s.iterdir()):
        for src in embedding_sources(role):
            try:
                text = src.read_text(errors="ignore")
            except OSError:
                continue
            for target in cross_role_files(text):
                if target.split("/")[2] != role.name:
                    found.setdefault(target, set()).add(role.name)
    return found
