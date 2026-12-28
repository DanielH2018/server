"""`findings.py` and `probe.py` run from a tree holding only the fan-out snapshot's paths.

Another repo's batch runs this repo's tools from `.fanout/server`, which holds only
`launch.SNAPSHOT_PATHS`, so a module-level read of any other path crashes them there.
"""

import os
import shutil
import sys
from pathlib import Path

import pytest
from dev.fanout_lib.launch import SNAPSHOT_PATHS
from lib.proc_testing import run as run_proc
from lib.repo_paths import REPO


def _snapshot_only_tree(root):
    for rel in SNAPSHOT_PATHS:
        src, dst = REPO / rel, root / rel
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
        elif src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return root


@pytest.mark.parametrize(
    ("argv", "printed"),
    [
        (["scripts/dev/findings.py", "open", "--help"], "usage:"),
        (["scripts/diagnostics/probe.py", "--list"], "landing"),
    ],
    ids=["findings", "probe"],
)
def test_a_tool_runs_from_a_snapshot_only_tree(argv, printed, tmp_path):
    root = _snapshot_only_tree(tmp_path)
    assert not (root / "k8s").exists()
    # `-S` skips the editable install's `.pth`, which would import `dev` from this checkout.
    # The nightly sweep's `uv run --with` spreads the packages over several site-packages.
    packages = [p for p in sys.path if Path(p).name == "site-packages"]
    path = os.pathsep.join([str(root / "scripts"), *packages])
    env = {**os.environ, "PYTHONPATH": path}
    python = [sys.executable, "-S"]

    run = run_proc([*python, *argv], cwd=root, env=env)

    assert run.returncode == 0, run.stderr
    assert printed in run.stdout
    where = "import dev.findings_lib.cli as m; print(m.__file__)"
    loaded = run_proc([*python, "-c", where], cwd=root, env=env).stdout
    assert loaded.startswith(str(root)), loaded
