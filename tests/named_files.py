"""Keep pytest from building a node for every sibling of each test file a run names.

Registered as a plugin from `addopts` in pyproject.toml, beside `leakguard` and `xdist_width`.
pytest never deduplicates a file given on the command line, so it re-collects the file's directory
once per file argument, and builds a `Module` node for every test file there each time.

A path is skipped when it is not a named path, does not lead to one, and is not inside a
directory the run named. A run with no arguments collects its `testpaths` directories, and a
directory argument collects everything below it, so both see every file.

Run: uv run pytest tests/repo/suite/test_named_files.py
"""

import functools
from pathlib import Path

import pytest

_session: pytest.Session | None = None


def pytest_sessionstart(session: pytest.Session) -> None:
    global _session
    _session = session
    _inside_a_named_directory.cache_clear()


@functools.cache
def _inside_a_named_directory(directory: Path) -> bool:
    assert _session is not None
    return _session.isinitpath(directory) or (
        directory.parent != directory and _inside_a_named_directory(directory.parent)
    )


@pytest.hookimpl(tryfirst=True)
def pytest_ignore_collect(collection_path: Path) -> bool | None:
    """Skip a path no named path leads to and no named directory holds, before any lookup.

    A directory a named file sits under passes `isinitpath(with_parents=True)`, so only a
    sibling that cannot hold anything the run named is skipped.
    """
    if _session is None:
        return None
    if _session.isinitpath(collection_path, with_parents=True):
        return None
    if _inside_a_named_directory(collection_path.parent):
        return None
    return True
