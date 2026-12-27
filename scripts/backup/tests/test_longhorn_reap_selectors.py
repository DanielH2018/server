#!/usr/bin/env python3
"""Tests for longhorn_reap_lib/selection.py, the migrated-chain, seeds and hand-made selections.

These selectors read the backups `classify_backups` drops: Completed, with no RecurringJob label.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_selectors.py
"""

from backup.longhorn_reap_lib import selection as selectors
from _reap_entrypoint_harness import _backup


def _claimed(name, vol, created, job, pvc, state="Completed"):
    """A Backup CR carrying the KubernetesStatus label Longhorn writes, as compact JSON."""
    return _backup(name, vol, created, job, state=state, pvc=pvc)


def test_migrated_chain_refuses_a_volume_list_without_the_claims_own_volume():
    """An empty or mis-parsed list makes every backup stranded and deletes a live chain."""
    chain = selectors.select_migrated_chain(
        [_claimed("live-0", "pvc-new", "2026-08-20T00:00:00Z", "", "sonarr-config")],
        set(),
        claim="sonarr-config",
        current_volume="pvc-new",
    )
    assert "does not contain sonarr-config's own volume" in (chain.refusal or "")


def test_migrated_chain_takes_only_this_claims_backups():
    """The PVC is compared as a parsed field, so `n8n-data` cannot select `n8n-data-something`."""
    chain = selectors.select_migrated_chain(
        [
            _claimed("mine", "pvc-gone", "2026-08-14T00:00:00Z", "", "n8n-data"),
            _claimed(
                "longer", "pvc-gone-2", "2026-08-14T00:00:00Z", "", "n8n-data-something"
            ),
            _claimed("live", "pvc-new", "2026-08-20T00:00:00Z", "", "n8n-data"),
            _claimed(
                "errored",
                "pvc-gone",
                "2026-08-13T00:00:00Z",
                "",
                "n8n-data",
                state="Error",
            ),
        ],
        {"pvc-new"},
        claim="n8n-data",
        current_volume="pvc-new",
    )
    assert [name for name, *_ in chain.stranded] == ["mine"]


def test_a_claim_no_backup_records_is_refused_not_narrowed_to_nothing():
    """A volume name passed where a claim name belongs must not read as "already retired"."""
    backups = [
        _claimed("seed-pvc-a", "pvc-a", "2026-08-10T00:00:00Z", "", "valheim-config"),
        _backup("rot-a1", "pvc-a", "2026-08-20T00:00:00Z", "weekly-backup-d2"),
        _backup("rot-a2", "pvc-a", "2026-08-19T00:00:00Z", "weekly-backup-d2"),
    ]
    seeds = selectors.select_seeds(backups, {"pvc-a"}, claim="pvc-a")
    assert seeds.superseded == []
    assert "no Completed backup records the PVC pvc-a" in (seeds.refusal or "")


def _hand_made_store(*rotation_stamps):
    """The wg-easy shape: one hand-made backup from August beside this volume's rotation."""
    return [
        _claimed(
            "backup-7e481e73", "pvc-a", "2026-08-23T00:00:00Z", "", "wg-easy-config"
        ),
        *(
            _backup("rot-%d" % i, "pvc-a", stamp, "weekly-backup-d4")
            for i, stamp in enumerate(rotation_stamps)
        ),
    ]


def test_a_hand_made_backup_newer_than_the_rotations_oldest_is_kept():
    """One taken after the rotation started may be a deliberate extra recovery point."""
    selected = selectors.select_hand_made(
        _hand_made_store("2026-08-20T00:00:00Z", "2026-12-17T00:00:00Z"), {"pvc-a"}
    )
    assert selected.superseded == []
    reasons = {name: reason for name, _vol, reason in selected.kept}
    assert "not older" in reasons["backup-7e481e73"]


def test_a_hand_made_backup_whose_stamp_does_not_parse_is_kept():
    store = [
        _claimed("backup-undated", "pvc-a", "", "", "wg-easy-config"),
        *_hand_made_store("2026-12-10T00:00:00Z", "2026-12-17T00:00:00Z")[1:],
    ]
    selected = selectors.select_hand_made(store, {"pvc-a"})
    assert selected.superseded == []
    reasons = {name: reason for name, _vol, reason in selected.kept}
    assert "does not parse" in reasons["backup-undated"]
