#!/usr/bin/env python3
"""Tests for longhorn_reap_lib/logic.py, the pure strays classifier.

Every floor gets an `..._is_clean` / `..._is_flagged` pair per CLAUDE.md's red-proof rule: one
input the floor must keep, one it must reap. The FLOOR 1 case additionally covers a FLOOR 1 that is
inoperative because kubectl jsonpath cannot iterate a label MAP: nothing else catches it,
because the dry run's own "0 reapable" output reads as success.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_logic.py
"""

from backup.longhorn_reap_lib import logic
from _reap_entrypoint_harness import _backup


def test_resolve_kubeconfig_uses_readonly_when_no_delete_is_requested():
    path, err = logic.resolve_kubeconfig(
        needs_admin=False,
        admin_readable=False,
        admin_path="/etc/rancher/k3s/k3s.yaml",
        readonly_path="/home/ubuntu/.kube/config",
        sudo_hint="sudo x --apply",
    )
    assert err is None
    assert path == "/home/ubuntu/.kube/config"


def test_resolve_kubeconfig_uses_admin_when_readable_and_needed():
    path, err = logic.resolve_kubeconfig(
        needs_admin=True,
        admin_readable=True,
        admin_path="/etc/rancher/k3s/k3s.yaml",
        readonly_path="/home/ubuntu/.kube/config",
        sudo_hint="sudo x --apply",
    )
    assert err is None
    assert path == "/etc/rancher/k3s/k3s.yaml"


# classify_backups: FLOOR 1 (current tier has produced nothing)


def test_a_hand_triggered_probe_backup_cannot_stand_in_as_tier_evidence():
    """A hand-triggered probe backup must not count as tier evidence.

    The jsonpath bug's effect was an EMPTY ownership map (OWNER_COUNT==0 for every volume), so
    `owner.get(vol, "")` returned "" for wg-easy-config specifically -- not a mismatched real
    group name. A fixture with a POPULATED owner map (e.g. `{"wg-easy-config":
    "weekly-backup-d3"}`) cannot exercise the danger: an empty probe JOB never equals a real
    group name either way, so a regression that dropped the `if not job: continue` skip would
    still pass a populated-owner fixture by coincidence. This one uses owner={}, matching what
    the jsonpath bug actually produced, so the probe's job=="" DOES equal owner.get(vol,"")=="" --
    which is exactly the condition the skip has to guard against.
    """
    owner: dict[
        str, str
    ] = {}  # wg-easy-config resolves to no owner, as the jsonpath bug did
    backups = [
        _backup("probe", "wg-easy-config", "2026-08-19T00:00:00Z", job=""),
        _backup(
            "stray-newest", "wg-easy-config", "2026-08-16T00:00:00Z", "daily-backup"
        ),
        _backup("stray-b", "wg-easy-config", "2026-08-15T00:00:00Z", "daily-backup"),
        _backup("stray-c", "wg-easy-config", "2026-08-14T00:00:00Z", "daily-backup"),
        _backup(
            "stray-oldest", "wg-easy-config", "2026-08-13T00:00:00Z", "daily-backup"
        ),
    ]
    result = logic.classify_backups(backups, owner, existing_volumes={"wg-easy-config"})

    assert result.candidates == []
    assert "probe" not in {name for name, *_ in result.kept}
    assert "probe" not in {name for name, *_ in result.candidates}
    kept = {name for name, *_ in result.kept}
    assert kept == {"stray-newest", "stray-b", "stray-c", "stray-oldest"}


def test_a_stray_with_an_empty_snapshotcreatedat_is_kept_not_reaped():
    owner = {"vol-a": "weekly-backup-d3"}
    backups = [
        _backup("current-1", "vol-a", "2026-08-20T00:00:00Z", "weekly-backup-d3"),
        _backup("stray-real", "vol-a", "2026-08-17T00:00:00Z", "daily-backup"),
        _backup("stray-unknown-age", "vol-a", "", "daily-backup"),
    ]
    result = logic.classify_backups(backups, owner, existing_volumes={"vol-a"})
    assert "stray-unknown-age" not in {n for n, *_ in result.candidates}
    kept = {n for n, _vol, _reason in result.kept}
    assert "stray-unknown-age" in kept
    # the real-timestamped stray still claims the FLOOR 2 floor as before
    assert "stray-real" in kept


def test_creation_order_decides_the_floor_not_listing_order():
    owner = {"vol-a": "weekly-backup-d3"}
    backups = [
        _backup("current-1", "vol-a", "2026-08-20T00:00:00Z", "weekly-backup-d3"),
        _backup("stray-1", "vol-a", "2026-08-16T23:00:00Z", "daily-backup"),
        _backup("stray-2", "vol-a", "2026-08-16T22:30:00-02:00", "daily-backup"),
    ]
    forward = logic.classify_backups(backups, owner, existing_volumes={"vol-a"})
    backward = logic.classify_backups(
        list(reversed(backups)), owner, existing_volumes={"vol-a"}
    )
    assert (
        {n for n, *_ in forward.kept} == {n for n, *_ in backward.kept} == {"stray-2"}
    )
    assert (
        [n for n, *_ in forward.candidates]
        == [n for n, *_ in backward.candidates]
        == ["stray-1"]
    )
