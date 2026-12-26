"""The repo's xdist runs start the heaviest modules first; every other run keeps its order.

The behaviour tests run a real pytest subprocess over a scratch tree whose modules no table
lists, so they weigh the same and order by path. `b` holds fewer tests and is named first.

Run: uv run pytest tests/repo/suite/test_heavy_first.py
"""

import os
import re
import subprocess
import sys
from pathlib import Path

from _helpers import REPO


def _ran(tmp_path: Path, *args: str) -> list[str]:
    """The modules of a scratch run, in the order pytest reported their first test."""
    for name, tests in (("a", 2), ("b", 1)):
        (tmp_path / f"test_{name}.py").write_text(
            "".join(f"def test_{i}():\n    pass\n" for i in range(tests))
        )
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = os.pathsep.join([str(REPO / "tests"), str(REPO / "scripts")])
    # The nightly sweep installs pytest-randomly, which would shuffle this run too.
    flags = ["-v", "-p", "heavy_first", "-p", "no:randomly"]
    flags += ["--dist", "loadscope", "--no-loadscope-reorder"]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", *flags, *args, "test_b.py", "test_a.py"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return list(dict.fromkeys(re.findall(r"test_(\w)\.py::", done.stdout)))


def test_an_xdist_run_is_reordered_and_a_serial_run_is_not(tmp_path: Path) -> None:
    assert _ran(tmp_path, "-n", "1") == ["a", "b"]
    assert _ran(tmp_path, "-n", "0") == ["b", "a"]
