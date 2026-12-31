#!/usr/bin/env python3
"""Every way the reaper must fail closed, run as an operator runs it.

An unreadable input, a missing kubeconfig and an unprivileged --apply each end in a named
refusal, never a traceback and never a delete. What a run selects is in the `..._cli.py` suites
beside this one.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_entrypoints.py
"""

import sys

import pytest

from _reap_entrypoint_harness import REAP_ENTRY, _run, _volume


@pytest.mark.parametrize(
    ("null_kind", "named"),
    [
        ("volumes", "volume list"),
        ("recurringjobs", "RecurringJob list"),
        ("backups", "backup list"),
    ],
)
def test_a_null_list_body_aborts_by_name_and_deletes_nothing(
    tmp_path, null_kind, named
):
    # `kubectl` prints a bare `null` for some empty CRD lists; it must not raise AttributeError.
    fixtures = {
        "recurringjobs": [
            {"metadata": {"name": "daily-backup"}, "spec": {"groups": ["daily-backup"]}}
        ],
        "volumes": [_volume("vol-a", "daily-backup")],
    }
    proc, calls = _run([], fixtures, tmp_path, null_kinds=[null_kind])
    assert proc.returncode == 1
    assert f"ABORT: unparseable {named}" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


def test_a_dry_run_refuses_when_readonly_kubeconfig_is_unset(tmp_path):
    # An unset readonly kubeconfig must not fall through to the caller's KUBECONFIG, which as root
    # is the admin one.
    proc, calls = _run([], {}, tmp_path, readonly_kubeconfig_set=False)
    assert proc.returncode == 1
    assert "LONGHORN_REAP_READONLY_KUBECONFIG is not set" in proc.stderr
    assert calls == []


def test_an_unprivileged_apply_prints_the_sudo_command_that_would_work(tmp_path):
    proc, calls = _run(["--apply"], {}, tmp_path)
    assert proc.returncode == 1, proc.stdout
    assert f"sudo {sys.executable} -B {REAP_ENTRY} --apply" in proc.stderr
    assert calls == []
