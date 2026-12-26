#!/usr/bin/env python3
"""Tests for the SessionStart hook's dirty-primary warning.

A single stray file in the primary checkout `/home/ubuntu/server` makes `homelab-checkout-sync`
refuse every run, so the primary checkout lags `origin/master`. The isolation guard refuses a
git command targeting the shared checkout, so a session structurally cannot inspect the cause.
This banner is the only place that cause reaches it.

Run: uv run pytest .claude/hooks/tests/session_health/test_session_health_dirty_primary.py
"""

from _session_health import hook as _mod
from lib.proc_testing import fake_bin, path_with


# The primary checkout the dirty-primary read is pointed at.
_PRIMARY = "/home/ubuntu/server"

_DIRTY = " M tests/services/traefik/test_traefik_edge_selfcheck.py\n"


def _problems(porcelain=""):
    return _mod.dirty_primary_problems(
        primary=lambda: _PRIMARY, status=lambda path: porcelain
    )


def test_dirty_primary_checkout_is_flagged():
    lines = _problems(porcelain=_DIRTY)
    assert len(lines) == 1
    assert "/home/ubuntu/server" in lines[0]
    assert "tests/services/traefik/test_traefik_edge_selfcheck.py" in lines[0]
    # The consequence, not just the state: the job the dirty tree parks.
    assert "homelab-checkout-sync" in lines[0]
    assert "exit 4" not in lines[0]


def test_clean_primary_checkout_is_not_flagged():
    assert _problems(porcelain="") == []


def test_untracked_only_primary_checkout_is_flagged_with_its_code():
    """`git status --porcelain` counts untracked files, so the tree can be dirty with nothing
    modified."""
    lines = _problems(porcelain="?? site/index.html\n")
    assert len(lines) == 1
    assert "?? site/index.html" in lines[0]


def test_dirty_line_summarises_beyond_the_path_limit():
    porcelain = "".join(f" M file{i}.py\n" for i in range(_mod.PRIMARY_DIRTY_LIMIT + 3))
    lines = _problems(porcelain=porcelain)
    assert "+3 more" in lines[0]
    assert f"file{_mod.PRIMARY_DIRTY_LIMIT + 2}.py" not in lines[0]


def test_the_real_status_read_takes_no_optional_locks_on_the_shared_checkout(
    tmp_path, monkeypatch
):
    """A plain `git status` writes `.git/index` in the tree it reads.

    That is the shared checkout, where `homelab-checkout-sync` could collide on `index.lock`.
    """
    argv = tmp_path / "argv"
    git = f"#!/bin/sh\necho \"$*\" >> {argv}\necho '?? stray.txt'\n"
    monkeypatch.setenv("PATH", path_with(fake_bin(tmp_path / "bin", git=git)))
    [line] = _mod.dirty_primary_problems(primary=lambda: str(tmp_path))
    assert "?? stray.txt" in line
    assert argv.read_text() == "--no-optional-locks status --porcelain\n"
