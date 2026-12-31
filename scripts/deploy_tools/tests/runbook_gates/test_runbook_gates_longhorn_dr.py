"""`runbook_gates.py longhorn-dr` against a fake kubectl: each gate's clean/flagged pair, the stop
order, and the exit code naming the gate.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_longhorn_dr.py
"""

import io
import json
from datetime import UTC, datetime

import pytest
from _gates_fakes import fake_tools, target
from deploy_tools.runbook_gates_lib import longhorn_dr as gates
from lib.longhorn_lib.longhorn_objects import BackupTarget, LonghornVolume


def _backup_volume(
    name: str, target: str, pvc: tuple[str, str] | None, volume: str = ""
) -> dict:
    labels = {}
    if pvc is not None:
        # Longhorn writes the PVC binding as a JSON document inside one label value.
        labels["KubernetesStatus"] = json.dumps(
            {"namespace": pvc[0], "pvcName": pvc[1], "pvStatus": "Bound"}
        )
    return {
        "metadata": {"name": name},
        "spec": {"backupTargetName": target, "volumeName": volume},
        "status": {"labels": labels, "lastBackupName": "backup-1"},
    }


def _volume(name: str, pvc: tuple[str, str], from_backup: str = "") -> dict:
    return {
        "metadata": {"name": name},
        "spec": {"fromBackup": from_backup},
        "status": {"kubernetesStatus": {"namespace": pvc[0], "pvcName": pvc[1]}},
    }


SYNCED = {
    "items": [
        _backup_volume(
            "pvc-old-a-1234", "default", ("homelab", "radarr-config"), "pvc-old-a"
        ),
        _backup_volume("pvc-old-b-5678", "r2", ("homelab", "authelia-config")),
        _backup_volume("pvc-old-c-9abc", "default", None),
    ]
}
NO_VOLUMES = {"items": []}
NOW = 1_800_000_000.0


def _read_target(
    name: str, *, url: str = "s3://bucket@auto/", ago_s: float = 60
) -> dict:
    """A target Longhorn last read `ago_s` before NOW."""
    item = target(name, url, bool(url))
    item["status"]["lastSyncedAt"] = datetime.fromtimestamp(NOW - ago_s, UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return item


READ_TARGETS = {"items": [_read_target("default"), _read_target("r2")]}


def _targets(doc: dict) -> list[BackupTarget]:
    return [BackupTarget.from_item(item) for item in doc["items"]]


def _backup_volumes(doc: dict) -> list[gates.BackupVolume]:
    return [gates.BackupVolume.from_item(item) for item in doc["items"]]


def _volumes(doc: dict) -> list[LonghornVolume]:
    return [LonghornVolume.from_item(item) for item in doc["items"]]


def _run(targets=READ_TARGETS, backup_volumes=SYNCED, volumes=NO_VOLUMES):
    tools = fake_tools(
        {
            gates.TARGETS_ARGS: targets,
            gates.BACKUP_VOLUMES_ARGS: backup_volumes,
            gates.VOLUMES_ARGS: volumes,
        }
    )
    out = io.StringIO()
    code = gates.run_gates(tools=tools, now=NOW, out=out)
    return code, out.getvalue()


# Gate 1: each store was read since the rebuild


def test_two_targets_read_within_the_hour_that_hold_volumes_are_clean():
    assert (
        gates.unread_targets(
            _targets(
                {
                    "items": [
                        _read_target("default", ago_s=3599),
                        _read_target("r2"),
                    ]
                }
            ),
            _backup_volumes(SYNCED),
            NOW,
        )
        == []
    )


@pytest.mark.parametrize(
    ("r2", "says"),
    [
        pytest.param([], "r2 (no such backup target)", id="no-r2-target"),
        pytest.param(
            [_read_target("r2", url="")],
            "r2 (disarmed: backupTargetURL is empty)",
            id="a-b2-only-bring-up",
        ),
        pytest.param(
            [target("r2", "s3://bucket@auto/", False)],
            "r2 (armed, available=False)",
            id="unavailable",
        ),
        pytest.param(
            [target("r2", "s3://bucket@auto/", True)],
            "r2 (never read — force a sync, step 3 of "
            "docs/recovery/longhorn-disaster-recovery.md)",
            id="never-read",
        ),
        pytest.param(
            [_read_target("r2", ago_s=3600)],
            "r2 (last read 60 minutes ago, the limit is under 60 — force a sync, step 3 of "
            "docs/recovery/longhorn-disaster-recovery.md)",
            id="read-an-hour-ago",
        ),
    ],
)
def test_a_target_not_read_since_the_rebuild_is_flagged(r2, says):
    targets = {"items": [_read_target("default"), *r2]}
    assert gates.unread_targets(_targets(targets), _backup_volumes(SYNCED), NOW) == [
        says
    ]


def test_a_read_target_with_no_backup_volume_is_flagged():
    only_default = {"items": [_backup_volume("x", "default", None)]}
    assert gates.unread_targets(
        _targets(READ_TARGETS), _backup_volumes(only_default), NOW
    ) == [
        "r2 (no BackupVolume yet — force a sync, step 3 of "
        "docs/recovery/longhorn-disaster-recovery.md)"
    ]


# Gate 2: nothing provisioned empty


def test_no_live_volume_or_a_restored_one_is_clean():
    assert gates.provisioned_empty(_backup_volumes(SYNCED), _volumes(NO_VOLUMES)) == []
    restored = {
        "items": [
            _volume(
                "pvc-new-1", ("homelab", "radarr-config"), "s3://...?backup=b&volume=v"
            )
        ]
    }
    assert gates.provisioned_empty(_backup_volumes(SYNCED), _volumes(restored)) == []


def test_an_empty_volume_under_a_backed_up_name_is_flagged():
    live = {
        "items": [
            _volume("pvc-new-1", ("homelab", "radarr-config")),
            _volume("pvc-new-2", ("homelab", "no-backup-here")),
        ]
    }
    assert gates.provisioned_empty(_backup_volumes(SYNCED), _volumes(live)) == [
        "homelab/radarr-config is bound to pvc-new-1, provisioned empty — "
        "Flux ran before the restore (backup volume pvc-old-a-1234)"
    ]


def test_the_original_volume_an_etcd_restore_brings_back_is_flagged_as_such():
    live = {"items": [_volume("pvc-old-a", ("homelab", "radarr-config"))]}
    assert gates.provisioned_empty(_backup_volumes(SYNCED), _volumes(live)) == [
        "homelab/radarr-config is bound to its original volume pvc-old-a, "
        "never lost or brought back as an object by an etcd restore — a healthy one "
        "needs no restore; restore a faulted one from pvc-old-a-1234 only when "
        "daniel-server is up and holds no usable copy, by *Restoring a volume under its own name*, "
        "because the delete also removes the claim "
        "(docs/recovery/longhorn-disaster-recovery.md)"
    ]


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero():
    code, out = _run()
    assert code == 0, out
    assert out.count(" ok — ") == 2


@pytest.mark.parametrize(
    ("number", "docs"),
    [
        (1, {"targets": {"items": [target("default", "", False)]}}),
        (
            2,
            {
                "volumes": {
                    "items": [_volume("pvc-new-1", ("homelab", "radarr-config"))]
                }
            },
        ),
    ],
)
def test_the_exit_code_is_the_first_failing_gate(number, docs):
    code, out = _run(**docs)
    assert code == number
    assert f"gate {number} FAILED" in out
    assert f"gate {number + 1} " not in out
