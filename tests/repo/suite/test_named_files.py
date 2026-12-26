"""`named_files` skips the siblings of a named file only, and nothing a run's directory holds.

The scratch conftest prints every file that reaches `pytest_collect_file`, which is where pytest
builds a module node.

Run: uv run pytest tests/repo/suite/test_named_files.py
"""

from pathlib import Path

from _nested_pytest import run_nested_pytest

_CONFTEST = """
def pytest_collect_file(file_path, parent):
    print("REACHED", file_path.name)
"""


def test_a_named_directory_still_collects_every_file_in_it(tmp_path: Path) -> None:
    """A file one directory deeper included, as in every `testpaths` run."""
    nested = tmp_path / "suite" / "nested"
    nested.mkdir(parents=True)
    for file in (
        nested.parent / "test_a.py",
        nested.parent / "test_b.py",
        nested / "test_c.py",
    ):
        file.write_text("def test_one():\n    pass\n")
    (tmp_path / "conftest.py").write_text(_CONFTEST)
    done = run_nested_pytest(tmp_path, "-p", "named_files", "-s", "suite")
    assert done.returncode == 0, done.stdout + done.stderr
    reached = {
        line.split()[1]
        for line in done.stdout.splitlines()
        if line.startswith("REACHED ")
    }
    assert reached == {"test_a.py", "test_b.py", "test_c.py"}
