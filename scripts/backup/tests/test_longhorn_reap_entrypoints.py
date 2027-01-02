#!/usr/bin/env python3
"""Every way the reaper must fail closed.

An unreadable input and an unprivileged --apply each end in a named
refusal, never a traceback and never a delete. What a run selects is in the `..._cli.py` suites
beside this one.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_entrypoints.py
"""

import sys

import pytest

from backup import longhorn_reap
from _reap_entrypoint_harness import _run, _volume


@pytest.mark.parametrize(
    ("null_kind", "named"),
    [
        ("volumes", "volume list"),
        ("recurringjobs", "RecurringJob list"),
        ("backups", "backup list"),
    ],
)
def test_a_null_list_body_aborts_by_name_and_deletes_nothing(null_kind, named):
    # `kubectl` prints a bare `null` for some empty CRD lists; it must not raise AttributeError.
    fixtures = {
        "recurringjobs": [
            {"metadata": {"name": "daily-backup"}, "spec": {"groups": ["daily-backup"]}}
        ],
        "volumes": [_volume("vol-a", "daily-backup")],
    }
    proc, calls = _run([], fixtures, null_kinds=[null_kind])
    assert proc.returncode == 1
    assert f"ABORT: unparseable {named}" in proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert not any("delete" in c for c in calls)


def test_a_refused_apply_prints_the_command_with_every_flag_it_was_given(capsys):
    args = ["--mode", "hand-made", "--claim", "wg-easy-config", "--apply"]
    assert longhorn_reap.main(args) == 1
    hint = f"sudo {sys.executable} -B {longhorn_reap.SCRIPT} {' '.join(args)}"
    assert hint in capsys.readouterr().err
