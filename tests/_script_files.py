"""Which files under `scripts/` are first-party scripts, for the tests that cover each one."""

import ast
from pathlib import Path

_EXCLUDED_PREFIXES = ("test_", "_")
# No person or cron runs these; editing one renames the Job, so the entry-point rules do not reach
# them.
_JOB_FILES = "job_files"


def _is_script(path: Path) -> bool:
    return (
        path.is_file()
        and path.suffix in (".py", ".sh")
        and path.name != "conftest.py"
        and not path.name.startswith(_EXCLUDED_PREFIXES)
        and _JOB_FILES not in path.parts
        and "__pycache__" not in path.parts
    )


def script_files(scripts: Path) -> list[Path]:
    """Every script and module under `scripts`, at any depth, its tests left out."""
    return sorted(
        (p for p in scripts.rglob("*") if _is_script(p)), key=lambda p: p.name
    )


def has_main_guard(text: str) -> bool:
    """Whether Python source has a module-level `if __name__ == ...` block of its own."""
    try:
        body = ast.parse(text).body
    except SyntaxError, ValueError:
        return False
    return any(
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        for node in body
    )
