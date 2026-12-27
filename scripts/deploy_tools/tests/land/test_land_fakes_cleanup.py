"""Guards _land_fakes.py's module-scope TemporaryDirectory against warning at interpreter exit.

Without its `atexit.register(tmp.cleanup)`, the implicit finalizer raises a `ResourceWarning`,
which `filterwarnings = ["error"]` turns into an exception. Inside an xdist worker that failed the
whole run, depending on load and with no failing test named (#1231). A bare subprocess prints the
same warning every time and exits 0, so stderr is what each test reads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_fakes_cleanup.py
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = TESTS_DIR.parents[1]


def _run(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(TESTS_DIR), str(SCRIPTS_DIR)]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_importing_land_fakes_warns_nothing_at_interpreter_exit():
    code = textwrap.dedent("""
        import warnings
        warnings.filterwarnings("error")
        import _land_fakes  # noqa: F401
    """)
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert "ResourceWarning" not in result.stderr, result.stderr


def test_the_guard_would_catch_the_unfixed_shape():
    code = textwrap.dedent("""
        import tempfile, warnings
        warnings.filterwarnings("error")
        _t = tempfile.TemporaryDirectory(
            prefix="land-primary-unfixed-", ignore_cleanup_errors=True
        )
    """)
    result = _run(code)
    assert "ResourceWarning" in result.stderr, result.stderr
