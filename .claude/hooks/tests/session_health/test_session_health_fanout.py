#!/usr/bin/env python3
"""Tests for the SessionStart banner's remote fan-out lines.

`remote_fanout_lines()` reads the run manifests, because `git worktree list` cannot see a
worktree on another host.

Run: uv run pytest .claude/hooks/tests/session_health/test_session_health_fanout.py
"""

import json

from _session_health import hook as _mod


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
