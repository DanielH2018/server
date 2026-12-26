"""The repo's xdist runs start the heaviest modules first; every other run keeps its order.

No table lists the scratch modules, so they weigh the same and order by path. `b` holds fewer
tests and is named first.

Run: uv run pytest tests/repo/suite/test_heavy_first.py
"""

import re
from pathlib import Path

from _nested_pytest import run_nested_pytest


def _ran(tmp_path: Path, workers: str) -> list[str]:
    """Each test a scratch run reported, as its module and number, in the order it did."""
    for name, tests in (("a", 2), ("b", 1)):
        (tmp_path / f"test_{name}.py").write_text(
            "".join(f"def test_{i}():\n    pass\n" for i in range(tests))
        )
    flags = ["-v", "-p", "heavy_first", "--dist", "loadscope", "--no-loadscope-reorder"]
    done = run_nested_pytest(tmp_path, *flags, "-n", workers, "test_b.py", "test_a.py")
    assert done.returncode == 0, done.stdout + done.stderr
    reported = re.findall(r"test_(\w)\.py::test_(\d)", done.stdout)
    return list(dict.fromkeys(module + number for module, number in reported))


def test_an_xdist_run_is_reordered_and_drops_no_test_and_a_serial_run_is_not(
    tmp_path: Path,
) -> None:
    assert _ran(tmp_path, "1") == ["a0", "a1", "b0"]
    assert _ran(tmp_path, "0") == ["b0", "a0", "a1"]
