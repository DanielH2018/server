#!/usr/bin/env python3
"""The backups reaper's hand-made mode, run as real subprocesses.

Sibling of `test_longhorn_reap_backups_cli.py`, which covers the default strays mode. What these
pin is the I/O shell around `select_hand_made`: what --apply deletes, how --claim and
--seed-floor narrow it, and which flags each mode refuses. The selection itself is covered
against fixtures in `test_longhorn_reap_selectors.py`.

The stub `k3s` and the staging harness are shared in `_reap_entrypoint_harness.py`.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_backups_modes_cli.py
"""

import pytest

from _reap_entrypoint_harness import (
    BACKUPS_ENTRY,
    _backup,
    _delete_names,
    _run,
    _volume,
)


def _hand_made_fixtures():
    """A hand-made backup and an unlabelled seed older than their rotation, and one below the floor."""
    return {
        "volumes": [
            _volume("pvc-a", "weekly-backup-d4"),
            _volume("pvc-b", "weekly-backup-d3"),
        ],
        "backups": [
            _backup(
                "backup-old",
                "pvc-a",
                "2026-08-23T00:00:00Z",
                None,
                pvc="wg-easy-config",
            ),
            _backup(
                "seed-pvc-a",
                "pvc-a",
                "2026-08-24T00:00:00Z",
                None,
                pvc="wg-easy-config",
            ),
            _backup("rot-a1", "pvc-a", "2026-12-10T00:00:00Z", "weekly-backup-d4"),
            _backup("rot-a2", "pvc-a", "2026-12-17T00:00:00Z", "weekly-backup-d4"),
            _backup(
                "backup-b", "pvc-b", "2026-08-23T00:00:00Z", None, pvc="sonarr-config"
            ),
            _backup("rot-b1", "pvc-b", "2026-12-10T00:00:00Z", "weekly-backup-d3"),
        ],
    }


def test_hand_made_apply_deletes_what_its_rotation_superseded(tmp_path):
    # pvc-b holds one rotation backup, below the default floor of 2, so its backup stays.
    proc, calls = _run(
        BACKUPS_ENTRY,
        ["--mode", "hand-made", "--apply"],
        _hand_made_fixtures(),
        tmp_path,
        admin_readable=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert _delete_names(calls) == ["seed-pvc-a", "backup-old"]
    assert [c for c in calls if "delete" in c][0] == [
        "kubectl",
        "-n",
        "longhorn-system",
        "delete",
        "backups.longhorn.io",
        "seed-pvc-a",
        "--ignore-not-found",
        "--timeout=120s",
    ]


def test_hand_made_raised_floor_keeps_what_the_default_floor_would_delete(tmp_path):
    proc, calls = _run(
        BACKUPS_ENTRY,
        ["--mode", "hand-made", "--seed-floor", "3", "--apply"],
        _hand_made_fixtures(),
        tmp_path,
        admin_readable=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert _delete_names(calls) == []


def test_hand_made_claim_narrows_the_apply_to_one_pvc(tmp_path):
    proc, calls = _run(
        BACKUPS_ENTRY,
        ["--mode=hand-made", "--claim=wg-easy-config", "--seed-floor=1", "--apply"],
        _hand_made_fixtures(),
        tmp_path,
        admin_readable=True,
    )
    assert proc.returncode == 0, proc.stderr
    # Every backup clears a floor of 1, so only the claim keeps sonarr-config's.
    assert _delete_names(calls) == ["seed-pvc-a", "backup-old"]


def _stray_fixtures():
    """One stray kept as the newest, FLOOR 2, and an older one that is reapable."""
    return {
        "volumes": [_volume("vol-a", "daily-backup")],
        "backups": [
            _backup("current", "vol-a", "2026-08-20T00:00:00Z", "daily-backup"),
            _backup("stray-2", "vol-a", "2026-08-15T00:00:00Z", "weekly-backup"),
            _backup("stray-1", "vol-a", "2026-08-14T00:00:00Z", "weekly-backup"),
        ],
    }


@pytest.mark.parametrize(
    ("args", "fixtures", "candidate", "count"),
    [
        pytest.param(
            [],
            _stray_fixtures(),
            "stray-1 vol-a 2026-08-14T00:00:00Z weekly-backup",
            1,
            id="strays",
        ),
        pytest.param(
            ["--mode", "hand-made"],
            _hand_made_fixtures(),
            "backup-old pvc-a 2026-08-23T00:00:00Z",
            2,
            id="hand-made",
        ),
    ],
)
def test_every_modes_dry_run_names_its_candidate_and_cost_and_deletes_nothing(
    tmp_path, args, fixtures, candidate, count
):
    """A short list reads as cheap, while the spend is ~1.28 Class C per stored block."""
    proc, calls = _run(BACKUPS_ENTRY, args, fixtures, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert candidate in proc.stdout
    assert f"dry run — {count} " in proc.stdout
    assert "1.28 Class C" in proc.stdout
    assert _delete_names(calls) == []


@pytest.mark.parametrize(
    "args",
    [
        ["--mode", "bogus"],
        ["--mode", "hand-made", "--apply-deleted-volumes"],
        ["--claim", "sonarr-config"],
        ["--seed-floor", "3"],
        ["--mode"],
        ["--mode", "hand-made", "--seed-floor", "0"],
        ["--mode", "hand-made", "--claim", "--apply"],
        ["--mode", "hand-made", "--clam", "sonarr-config", "--apply"],
    ],
    ids=[
        "unknown-mode",
        "deleted-volumes-outside-the-strays-mode",
        "claim-in-the-strays-mode",
        "seed-floor-outside-the-hand-made-mode",
        "mode-without-a-value",
        "seed-floor-below-one",
        "claim-does-not-take-the-next-flag-as-its-value",
        "misspelt-claim-never-widens-the-apply",
    ],
)
def test_a_flag_that_belongs_to_another_mode_is_rejected(tmp_path, args):
    """A mode flag silently ignored would read as a scope the run did not have."""
    proc, calls = _run(BACKUPS_ENTRY, args, {"volumes": []}, tmp_path)
    assert proc.returncode == 64, proc.stdout
    assert calls == []
