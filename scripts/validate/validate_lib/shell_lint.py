#!/usr/bin/env python3
"""Lint rendered shell scripts with `bash -n` and shellcheck.

The prek shellcheck hook reads the files git tracks, and identify never tags a `.j2` template as
shell. Each family of `render_templates.py` therefore hands the scripts its render ships to
`shell_errors`, which returns every script's errors at once rather than raising on the first.
"""

import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from lib.render_guard import dump_numbered
from validate.validate_lib.scratch import SCRATCH_ROOT

__all__ = [
    "is_shell",
    "shell_errors",
]

_SHELL_SHEBANG = re.compile(rb"#!.*\b(ba|da)?sh\b")

_NO_SHELLCHECK = (
    "shellcheck not found on PATH. The `shellcheck-py` dev dependency ships it, so run through "
    "`uv run`, which puts the synced venv on PATH"
)


def is_shell(content: bytes) -> bool:
    """Whether the first line of `content` names a shell as its interpreter."""
    return _SHELL_SHEBANG.match(content) is not None


def shell_errors(
    scripts: Mapping[str, bytes],
    upstream: Collection[str] = (),
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, str]:
    """The error of each script in `scripts` that `bash -n` or shellcheck flags, by its name.

    Prints each flagged script with its line numbers, because a caller renders into memory and
    leaves no file to open. A missing shellcheck is every script's error, so it cannot read as a
    clean sweep.

    Args:
        scripts: Each script's text under the name to report it by.
        upstream: The names of scripts this repo does not write, which get `bash -n` alone.
        which: The PATH lookup for shellcheck; a test passes its own.
    """
    shellcheck_bin = which("shellcheck")
    if not shellcheck_bin:
        return dict.fromkeys(scripts, _NO_SHELLCHECK)
    with tempfile.TemporaryDirectory(prefix="shell-lint-", dir=SCRATCH_ROOT) as tmp:
        names = {}
        for number, (name, content) in enumerate(scripts.items()):
            path = Path(tmp) / f"{number}.sh"
            path.write_bytes(content)
            names[path] = name
        errors = {
            path: f"bash -n: {err}"
            for path in names
            if (err := _bash_syntax_error(path))
        }
        linted = [p for p in names if p not in errors and names[p] not in upstream]
        errors |= {
            path: f"shellcheck: {found}"
            for path, found in _shellcheck(linted, shellcheck_bin).items()
        }
        for path in errors:
            print(f"\n----- rendered {names[path]} -----", file=sys.stderr)
            dump_numbered(path.read_text())
    return {names[path]: err for path, err in errors.items()}


def _bash_syntax_error(path: Path) -> str | None:
    """`bash -n` parses (never executes) the rendered script. Return an error string, or None."""
    proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    if proc.returncode != 0:
        return proc.stderr.strip() or f"exited {proc.returncode}"
    return None


def _shellcheck(paths: list[Path], shellcheck_bin: str) -> dict[Path, str]:
    """Run shellcheck ONCE over every rendered script; {path: findings} for the ones it flags.

    One process rather than one per file: shellcheck's start-up is ~0.26s on daniel-box, so
    a 20-script sweep spends ~5s launching it and well under a second checking anything.
    All severities, the repo default, matching
    the prek hook. `-f gcc` prints one `path:line:col: level: message [SCnnnn]` per finding, so
    a batch verdict attributes cleanly to the file it belongs to; the default format groups by
    `In <path> line N:` blocks, which would need parsing.
    """
    if not paths:
        return {}
    proc = subprocess.run(
        [shellcheck_bin, "-f", "gcc", *map(str, paths)], capture_output=True, text=True
    )
    if proc.returncode == 0:
        return {}
    by_path: dict[Path, list[str]] = {}
    for line in proc.stdout.splitlines():
        for path in paths:
            if line.startswith(f"{path}:"):
                by_path.setdefault(path, []).append(line[len(str(path)) + 1 :])
                break
    if not by_path:
        # Non-zero with nothing attributable (a bad flag, a crash): blame every file rather
        # than none, so a broken shellcheck cannot read as a clean sweep.
        msg = proc.stderr.strip() or f"exited {proc.returncode}"
        return dict.fromkeys(paths, msg)
    return {p: "\n".join(lines) for p, lines in by_path.items()}
