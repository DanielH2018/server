"""One real pytest run over a scratch tree, for the tests of the suite's own plugins."""

import os
import subprocess
import sys
from pathlib import Path

from _helpers import REPO
from lib.proc_testing import run


def run_nested_pytest(
    root: Path, *args: str, **env: str
) -> subprocess.CompletedProcess[str]:
    """Run pytest in `root` under a bare ini, so the repo's own `addopts` stay out.

    Args:
        root: The scratch tree, which holds the test modules.
        *args: pytest's arguments.
        **env: Variables laid over this process's, whose `PYTEST_*` ones the child never gets.
    """
    (root / "pytest.ini").write_text("[pytest]\n")
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    path = os.pathsep.join([str(REPO / "tests"), str(REPO / "scripts")])
    # The nightly sweep installs pytest-randomly, which would shuffle this run too.
    flags = ["-p", "no:cacheprovider", "-p", "no:randomly"]
    return run(
        [sys.executable, "-m", "pytest", *flags, *args],
        cwd=root,
        env={**inherited, "PYTHONPATH": path, **env},
        timeout=120,
    )
