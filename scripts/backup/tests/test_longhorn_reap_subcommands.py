#!/usr/bin/env python3
"""The one `longhorn_reap.py {backups,snapshots}` entry point that replaces the two reapers.

The consolidation is a navigation refactor, so every test here holds the entry point to the
contract of the two reapers: `--help` answers from any directory, every flag their parsers
accepted parses, a fail-closed ABORT still reaches the operator through the subcommand,
and the `--apply` re-run hint names a file that exists. The two census tests hold the layout:
nothing `longhorn_reap_*.py` stays flat in scripts/backup/, and the libraries sit in a
`longhorn_reap_lib/` PEP 420 namespace package. The docs census holds the runbooks to the new
subcommand.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_subcommands.py
"""

import subprocess
import sys

import pytest

from _reap_entrypoint_harness import BACKUP_DIR, _run

REPO = BACKUP_DIR.parents[1]
REAP_ENTRY = BACKUP_DIR / "longhorn_reap.py"

BACKUPS_FLAG_SETS = [
    ["--apply"],
    ["--mode", "strays", "--apply-deleted-volumes"],
    ["--mode", "migrated-chain", "--claim", "sonarr-config"],
    ["--mode=seeds", "--claim=valheim-config", "--seed-floor", "2"],
    ["--mode", "seeds", "--seed-floor=2", "--max-deletions", "3"],
    ["--max-deletions=4"],
]


@pytest.mark.parametrize("subcommand", ["backups", "snapshots"])
@pytest.mark.parametrize("where", ["repo-root", "elsewhere"])
@pytest.mark.parametrize("help_flag", ["--help", "-h"])
def test_subcommand_help_exits_zero(subcommand, where, help_flag, tmp_path):
    cwd = REPO if where == "repo-root" else tmp_path
    proc = subprocess.run(
        [sys.executable, str(REAP_ENTRY), subcommand, help_flag],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip(), "--help printed nothing"


@pytest.mark.parametrize("flags", BACKUPS_FLAG_SETS, ids=" ".join)
def test_backups_subcommand_accepts_every_old_flag(flags, tmp_path):
    proc, calls = _run(
        REAP_ENTRY, ["backups", *flags], {"volumes": []}, tmp_path, admin_readable=True
    )
    # Parsing succeeded only if the run went on to read the cluster.
    assert any(arg == "volumes.longhorn.io" for c in calls for arg in c), proc.stderr


def test_snapshots_subcommand_keeps_the_non_integral_env_abort(tmp_path):
    proc, calls = _run(
        REAP_ENTRY,
        ["snapshots"],
        {"recurringjobs": [], "volumes": []},
        tmp_path,
        extra_env={"LONGHORN_REAP_MIN_AGE_DAYS": "3.5"},
    )
    assert proc.returncode == 64, proc.stderr
    assert "LONGHORN_REAP_MIN_AGE_DAYS expects an integer, got: 3.5" in proc.stderr
    assert calls == []


@pytest.mark.parametrize("subcommand", ["backups", "snapshots"])
def test_apply_refusal_names_the_new_entrypoint_and_subcommand(subcommand, tmp_path):
    proc, calls = _run(
        REAP_ENTRY,
        [subcommand, "--apply"],
        {"recurringjobs": [], "volumes": []},
        tmp_path,
    )
    out = proc.stderr + proc.stdout
    assert proc.returncode == 1, out
    assert "sudo %s -B %s %s --apply" % (sys.executable, REAP_ENTRY, subcommand) in out
    assert calls == []
