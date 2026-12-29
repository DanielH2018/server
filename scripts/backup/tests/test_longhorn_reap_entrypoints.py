#!/usr/bin/env python3
"""Every way the two reapers must fail closed, run as an operator runs them.

An unreadable input, a missing kubeconfig and an unprivileged --apply each end in a named
refusal, never a traceback and never a delete. The per-subcommand behaviour is in the
`..._cli.py` suites beside this one.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_entrypoints.py
"""

import sys

import pytest

from _reap_entrypoint_harness import (
    BACKUPS_ENTRY,
    REAP_ENTRY,
    SNAPSHOTS_ENTRY,
    _run,
    _volume,
)

BOTH_REAPERS = pytest.mark.parametrize(
    "entry", [BACKUPS_ENTRY, SNAPSHOTS_ENTRY], ids=["backups", "snapshots"]
)


@pytest.mark.parametrize(
    ("entry", "null_kind", "named"),
    [
        pytest.param(BACKUPS_ENTRY, "volumes", "volume list", id="backups-volumes"),
        pytest.param(
            BACKUPS_ENTRY, "recurringjobs", "RecurringJob list", id="backups-jobs"
        ),
        pytest.param(BACKUPS_ENTRY, "backups", "backup list", id="backups-backups"),
        pytest.param(
            SNAPSHOTS_ENTRY, "recurringjobs", "RecurringJob list", id="snapshots-jobs"
        ),
        pytest.param(
            SNAPSHOTS_ENTRY, "snapshots", "snapshot list", id="snapshots-snapshots"
        ),
    ],
)
def test_a_null_list_body_aborts_by_name_and_deletes_nothing(
    tmp_path, entry, null_kind, named
):
    # `kubectl` prints a bare `null` for some empty CRD lists; it must not raise AttributeError.
    fixtures = {
        "recurringjobs": [
            {"metadata": {"name": "daily-backup"}, "spec": {"groups": ["daily-backup"]}}
        ],
        "volumes": [_volume("vol-a", "daily-backup")],
    }
    proc, calls = _run(entry, [], fixtures, tmp_path, null_kinds=[null_kind])
    assert proc.returncode == 1
    assert f"ABORT: unparseable {named}" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


@BOTH_REAPERS
def test_a_dry_run_refuses_when_readonly_kubeconfig_is_unset(tmp_path, entry):
    # An unset readonly kubeconfig must not fall through to the caller's KUBECONFIG, which as root
    # is the admin one.
    proc, calls = _run(entry, [], {}, tmp_path, readonly_kubeconfig_set=False)
    assert proc.returncode == 1
    assert "LONGHORN_REAP_READONLY_KUBECONFIG is not set" in proc.stderr
    assert calls == []


@BOTH_REAPERS
def test_apply_refusal_names_the_new_entrypoint_and_subcommand(tmp_path, entry):
    proc, calls = _run(entry, ["--apply"], {}, tmp_path)
    assert proc.returncode == 1, proc.stdout
    rerun = "sudo %s -B %s %s --apply" % (sys.executable, REAP_ENTRY, entry[1])
    assert rerun in proc.stderr
    assert calls == []
