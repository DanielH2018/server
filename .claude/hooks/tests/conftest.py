"""Shared fixtures for the SessionStart hook tests.

`test_the_hook_can_import_the_worktree_library_when_run_as_a_subprocess` runs session-health.py
as a real subprocess, so `main()` reaches `curl` against the live Prometheus, and would reach
`gh` for each stale worktree. `sops` is fenced too, so a probe path that starts to decrypt hits
the stub and not the real age key.
"""

import sys
from pathlib import Path

import pytest

from lib.proc_testing import fake_bin, path_with

# A stub that silently drops off PATH fails open.
_STUB_TEMPLATE = """#!/bin/sh
printf '%s\\n' "{name} $*" >> "$FENCE_CALLS"
"""

_FENCED_BINARIES = ("gh", "sops", "curl")


@pytest.fixture(autouse=True)
def _fence_external_binaries(tmp_path_factory, monkeypatch):
    """Put no-op recording stand-ins for `_FENCED_BINARIES` first on PATH.

    Returns the file every stub appends its argv to, one line per call as
    `<binary> <args...>`.
    """
    stub_dir = fake_bin(
        tmp_path_factory.mktemp("bin-stub"),
        **{name: _STUB_TEMPLATE.format(name=name) for name in _FENCED_BINARIES},
    )
    calls = stub_dir / "calls"
    calls.touch()
    monkeypatch.setenv("FENCE_CALLS", str(calls))
    monkeypatch.setenv("PATH", path_with(stub_dir))
    return calls


@pytest.fixture
def fenced_calls(_fence_external_binaries):
    """The file the stubbed `_FENCED_BINARIES` append to, one line per call."""
    return _fence_external_binaries


HOOKS = Path(__file__).resolve().parent.parent
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))
