#!/usr/bin/env python3
"""Tests for the SessionStart banner's remote fan-out lines.

Covers `remote_fanout_lines()`, which reads `~/.claude/fanout/<run-id>.json` manifests so the banner can name a fan-out worktree that
`git worktree list` cannot see because it was created on the other host.

Run: uv run pytest .claude/hooks/tests/session_health/test_session_health_fanout.py
"""

import importlib.util
import json
import os

_HOOKS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_HOOK = os.path.join(_HOOKS, "session-health.py")
_spec = importlib.util.spec_from_file_location("session_health", _HOOK)
assert _spec and _spec.loader, "spec_from_file_location found no loader"
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)


def test_remote_fanout_lines_skips_a_malformed_manifest_but_keeps_the_rest(tmp_path):
    # Not a dict at all -- data.get("batches", ...) would raise AttributeError.
    (tmp_path / "a-bad-list.json").write_text("[]")
    # A dict, but a batch missing the "branch" key the line-builder indexes -- KeyError.
    (tmp_path / "b-bad-missing-branch.json").write_text(
        json.dumps({"run_id": "bad", "batches": [{"host": "daniel-server"}]})
    )
    (tmp_path / "c-good.json").write_text(
        json.dumps(
            {
                "run_id": "r2",
                "batches": [
                    {"host": "daniel-server", "branch": "b", "issues": [2]},
                ],
            }
        )
    )
    lines = _mod.remote_fanout_lines(manifest_dir=tmp_path, local_host="daniel-box")
    assert lines == [
        "fan-out worktrees on other hosts "
        "(uv run python scripts/dev/fanout.py place status <run-id>):",
        "  • daniel-server: 1 batch in run r2",
    ]
