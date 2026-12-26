#!/usr/bin/env python3
"""The reap-orphan entry points' bootstrap, and every way they must fail closed.

Two subjects, both about the entry point rather than about either subcommand's output. The
import pair proves the scripts resolve their imports, `host_lib` included, when the script is
invoked directly, which is how an operator runs it (`uv run python
scripts/backup/longhorn_reap.py backups`). The fail-closed arms prove an unreadable input — a
`null` JSON body from kubectl, a non-integral env knob — produces a named ABORT rather than a
traceback, and never a delete.

The per-subcommand CLI behaviour is in `test_longhorn_reap_backups_cli.py` and
`test_longhorn_reap_snapshots_cli.py`; everything decision-shaped is covered against fixtures in
`test_longhorn_reap_logic.py`. All three CLI suites run through
`_reap_entrypoint_harness.py`.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_entrypoints.py
"""

from _reap_entrypoint_harness import (
    BACKUPS_ENTRY,
    SNAPSHOTS_ENTRY,
    _run,
    _volume,
)


# Null JSON bodies: ABORT, not a traceback


def test_backups_aborts_cleanly_when_the_volume_list_body_is_null(tmp_path):
    # A bare `null` body must print ABORT, not raise AttributeError.
    proc, calls = _run(
        BACKUPS_ENTRY, [], {"volumes": []}, tmp_path, null_kinds=["volumes"]
    )
    assert proc.returncode == 1
    assert "ABORT: unparseable volume list" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


def test_backups_aborts_cleanly_when_the_backup_list_body_is_null(tmp_path):
    fixtures = {"volumes": [_volume("vol-a", "daily-backup")], "backups": []}
    proc, calls = _run(BACKUPS_ENTRY, [], fixtures, tmp_path, null_kinds=["backups"])
    assert proc.returncode == 1
    assert "ABORT: unparseable backup list" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


def test_snapshots_aborts_cleanly_when_the_recurringjob_list_body_is_null(tmp_path):
    proc, calls = _run(
        SNAPSHOTS_ENTRY,
        [],
        {"recurringjobs": [], "volumes": []},
        tmp_path,
        null_kinds=["recurringjobs"],
    )
    assert proc.returncode == 1
    assert "ABORT: unparseable RecurringJob list" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


def test_snapshots_aborts_cleanly_when_the_snapshot_list_body_is_null(tmp_path):
    fixtures = {
        "recurringjobs": [
            {"metadata": {"name": "daily-backup"}, "spec": {"groups": ["daily-backup"]}}
        ],
        "volumes": [_volume("vol-a", "daily-backup")],
        "snapshots": [],
    }
    proc, calls = _run(
        SNAPSHOTS_ENTRY, [], fixtures, tmp_path, null_kinds=["snapshots"]
    )
    assert proc.returncode == 1
    assert "ABORT: unparseable snapshot list" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


# Non-integral env knobs: a named ABORT, not a traceback
