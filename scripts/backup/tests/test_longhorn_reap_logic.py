#!/usr/bin/env python3
"""Tests for longhorn_reap_lib/logic.py, the pure classifier both reapers share.

Every floor gets an `..._is_clean` / `..._is_flagged` pair per CLAUDE.md's red-proof rule: one
input the floor must keep, one it must reap. The FLOOR 1 case additionally covers a FLOOR 1 that is
inoperative because kubectl jsonpath cannot iterate a label MAP: nothing else catches it,
because the dry run's own "0 reapable" output reads as success.

Run: uv run pytest scripts/backup/tests/test_longhorn_reap_logic.py
"""

import pytest

from backup.longhorn_reap_lib import logic
from _reap_entrypoint_harness import _backup, _lh_volume, _snapshot


def _recurringjob(name, groups):
    return {"metadata": {"name": name}, "spec": {"groups": groups}}


def test_volumes_with_group_label_counts_only_labelled_volumes():
    volumes = [_lh_volume("a", group="weekly-backup-d3"), _lh_volume("b", group=None)]
    assert logic.volumes_with_group_label(volumes) == 1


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


_now = logic.parse_rfc3339_epoch("2026-08-20T00:00:00Z")
assert _now is not None
_NOW: float = _now


def test_a_stranded_snapshot_younger_than_the_age_floor_is_kept():
    # An absent key, not "": "" means the group label named a nonexistent RecurringJob, which is
    # refused.
    owner: dict[str, str] = {}
    snaps = [
        _snapshot("newest", "vol-a", "2026-08-19T18:00:00Z"),
        _snapshot("recent", "vol-a", "2026-08-19T00:00:00Z", job="daily-backup"),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    reasons = {name: reason for name, _vol, reason in result.kept}
    assert "younger than 3d" in reasons["recent"]


def test_a_detached_volumes_snapshot_is_kept_not_reaped():
    # A delete on a detached volume does not stick: no running engine coalesces it.
    # An absent key, not "": "" means the group label named a nonexistent RecurringJob, which is
    # refused.
    owner: dict[str, str] = {}
    snaps = [
        _snapshot("newest", "vol-a", "2026-08-19T00:00:00Z"),
        _snapshot("stale", "vol-a", "2026-08-10T00:00:00Z", job="daily-backup"),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached=set(), min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    reasons = {name: reason for name, _vol, reason in result.kept}
    assert "detached" in reasons["stale"]


def test_a_removed_newest_snapshot_does_not_consume_the_floor_slot():
    # An already-removed newest record must not take the FLOOR 1 slot from the newest live snapshot.
    owner: dict[str, str] = {}
    snaps = [
        _snapshot("removed-newest", "vol-a", "2026-08-19T00:00:00Z", removed=True),
        _snapshot("live-newest", "vol-a", "2026-08-10T00:00:00Z", job="daily-backup"),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    assert result.kept == []  # live-newest claims FLOOR 1, not even reported


@pytest.mark.parametrize("removed", [None, False], ids=["absent", "false"])
def test_an_unpopulated_markremoved_is_treated_as_not_removed(removed):
    # status.markRemoved is absent on a snapshot read moments after creation.
    owner: dict[str, str] = {}
    stale = _snapshot("stale", "vol-a", "2026-08-10T00:00:00Z", "daily-backup", removed)
    snaps = [_snapshot("newest", "vol-a", "2026-08-19T00:00:00Z"), stale]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert [n for n, *_ in result.candidates] == ["stale"]


def test_a_hand_taken_snapshot_with_no_job_label_is_never_a_candidate():
    # An absent key, not "": "" means the group label named a nonexistent RecurringJob, which is
    # refused.
    owner: dict[str, str] = {}
    snaps = [
        _snapshot("newest", "vol-a", "2026-08-19T00:00:00Z"),
        _snapshot("by-hand", "vol-a", "2026-08-10T00:00:00Z", job=None),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    assert result.kept == []


def test_the_truncated_job_name_prefix_match_keeps_a_weekly_shards_current_snapshot():
    # Longhorn truncates weekly-backup-d3 to `weekly-backup` in the snapshot label; the match must
    # be a prefix, not equality.
    group_job = logic.recurringjob_group_to_job(
        [_recurringjob("weekly-backup", ["weekly-backup-d3"])]
    )
    owner = logic.snapshot_owner_map(
        [_lh_volume("vol-a", group="weekly-backup-d3")], group_job
    )
    assert owner == {"vol-a": "weekly-backup"}
    snaps = [
        _snapshot("newest", "vol-a", "2026-08-19T00:00:00Z"),
        _snapshot(
            "second-newest-current",
            "vol-a",
            "2026-08-12T00:00:00Z",
            job="weekly-backup",
        ),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    assert result.kept == []


def test_an_unparseable_creation_time_is_kept_and_reported():
    # An absent key, not "": "" means the group label named a nonexistent RecurringJob, which is
    # refused.
    owner: dict[str, str] = {}
    snaps = [
        _snapshot("newest", "vol-a", "2026-08-19T00:00:00Z"),
        # Lexically below "newest" so the real newest sorts first and this one reaches the age
        # floor.
        _snapshot("bad-time", "vol-a", "2026-08-05Tgarbage", job="daily-backup"),
    ]
    result = logic.classify_snapshots(
        snaps, owner, attached={"vol-a"}, min_age_days=3, now_epoch=_NOW
    )
    assert result.candidates == []
    reasons = {name: reason for name, _vol, reason in result.kept}
    assert "unparseable creationTime" in reasons["bad-time"]


def test_recurringjob_group_to_job_maps_every_group_a_job_declares():
    mapping = logic.recurringjob_group_to_job(
        [_recurringjob("weekly-backup", ["weekly-backup-d0", "weekly-backup-d3"])]
    )
    assert mapping == {
        "weekly-backup-d0": "weekly-backup",
        "weekly-backup-d3": "weekly-backup",
    }
