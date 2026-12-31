from lib.longhorn_lib.longhorn_backups import GROUP_LABEL_PREFIX
from lib.longhorn_lib.longhorn_objects import (
    BackupTarget,
    LonghornSnapshot,
    LonghornVolume,
    VolumeState,
)


def test_a_volume_keeps_the_last_group_label_and_an_unknown_state_reads_unknown():
    labels = dict.fromkeys(
        [GROUP_LABEL_PREFIX + "default", GROUP_LABEL_PREFIX + "weekly-backup-d3"],
        "enabled",
    )
    volume = LonghornVolume.from_item(
        {
            "metadata": {"name": "pvc-a", "labels": labels},
            "status": {"state": "faulted"},
        }
    )
    assert volume.groups == ("default", "weekly-backup-d3")
    assert volume.group == "weekly-backup-d3"
    assert volume.state is VolumeState.UNKNOWN


def test_a_volume_with_no_group_label_has_no_group():
    volume = LonghornVolume.from_item(
        {
            "metadata": {"name": "pvc-a", "labels": {"app": "x"}},
            "status": {"state": "attached"},
        }
    )
    assert volume.group is None
    assert volume.state is VolumeState.ATTACHED


def test_a_volume_reads_its_robustness_claim_and_restore_source():
    volume = LonghornVolume.from_item(
        {
            "metadata": {"name": "pvc-a"},
            "spec": {"fromBackup": "s3://bucket?backup=b&volume=v"},
            "status": {
                "robustness": "degraded",
                "kubernetesStatus": {"namespace": "homelab", "pvcName": "app-config"},
            },
        }
    )
    assert (volume.robustness, volume.pvc, volume.from_backup) == (
        "degraded",
        ("homelab", "app-config"),
        True,
    )
    unbound = LonghornVolume.from_item({"metadata": {"name": "pvc-b"}})
    assert (unbound.created, unbound.backup_target, unbound.tier_since) == ("", "", "")
    assert (unbound.robustness, unbound.pvc, unbound.from_backup) == (
        "",
        ("", ""),
        False,
    )


def test_a_volume_reads_its_age_its_backup_target_and_when_it_joined_its_tier():
    volume = LonghornVolume.from_item(
        {
            "metadata": {
                "name": "pvc-a",
                "creationTimestamp": "2026-12-01T00:00:00Z",
                "annotations": {"homelab/tier-since": "2026-12-02T00:00:00Z"},
            },
            "spec": {"backupTargetName": "r2"},
        }
    )
    assert (volume.created, volume.backup_target, volume.tier_since) == (
        "2026-12-01T00:00:00Z",
        "r2",
        "2026-12-02T00:00:00Z",
    )


def test_a_snapshot_is_ready_only_when_ready_to_use_is_exactly_true():
    item = {
        "metadata": {"name": "snap-1"},
        "spec": {"volume": "pvc-a"},
        "status": {
            "readyToUse": True,
            "creationTime": "2026-12-01T00:00:00Z",
            "labels": {"RecurringJob": "daily-backup"},
        },
    }
    assert LonghornSnapshot.from_item(item) == LonghornSnapshot(
        "snap-1", "pvc-a", "2026-12-01T00:00:00Z", "daily-backup", False, True
    )
    item["status"]["readyToUse"] = "true"
    assert not LonghornSnapshot.from_item(item).ready


def test_a_blank_target_url_reads_disarmed_and_only_a_true_available_counts():
    target = BackupTarget.from_item(
        {
            "metadata": {"name": "default"},
            "spec": {"backupTargetURL": "   "},
            "status": {"available": "true"},
        }
    )
    assert target == BackupTarget("default", None, False, "", "")


def test_an_armed_target_reports_its_first_condition_message():
    target = BackupTarget.from_item(
        {
            "metadata": {"name": "r2"},
            "spec": {"backupTargetURL": "s3://bucket@auto/"},
            "status": {
                "available": False,
                "conditions": [
                    {
                        "type": "Unavailable",
                        "status": "True",
                        "message": "403 Forbidden",
                    },
                    {"type": "Other", "status": "True", "message": "second"},
                ],
            },
        }
    )
    assert target == BackupTarget("r2", "s3://bucket@auto/", False, "403 Forbidden", "")
