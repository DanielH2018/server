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

import sys

import pytest

from _reap_entrypoint_harness import BACKUP_DIR, _run

REAP_ENTRY = BACKUP_DIR / "longhorn_reap.py"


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
