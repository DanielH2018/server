"""The longhorn-seed script against a fixture API server, and the ConfigMap that ships it.

The CronJob's RBAC against these calls is in tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py,
and the plan's properties in test_longhorn_seed_properties.py.

Run: uv run pytest k8s/roles/longhorn-seed/tests/test_longhorn_seed.py
"""

from datetime import UTC, datetime

import longhorn_seed as ls
import pytest
from _k8s_render import render_role_template
from _seed_world import BASE, World, backup, target, volume
from lib import yaml_fast
from lib.json_types import as_object
from lib.longhorn_lib import longhorn_backups
from lib.repo_paths import JOB_FILES, K8S_ROLES

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
NEW = volume("pvc-0001", "homelab/jupyterlab-work", "weekly-backup-d3")


def run(world: World) -> int:
    return ls.main([], world, NOW, sleep=lambda _: None)


def test_a_new_weekly_volume_gets_a_labelled_snapshot_then_backup(capsys):
    world = World([NEW])
    assert run(world) == 0
    assert world.creates() == [
        ("POST", f"{BASE}/snapshots"),
        ("POST", f"{BASE}/backups"),
    ]
    (snapshot,) = world.snapshots.values()
    assert snapshot["metadata"]["name"] == "seed-0001"
    assert snapshot["spec"]["labels"]["RecurringJob"] == "weekly-backup-d3"
    created = world.lists["backups"][-1]
    assert created["metadata"]["labels"] == {
        "backup-target": "default",
        "backup-volume": "pvc-0001",
    }
    assert created["spec"]["labels"]["RecurringJob"] == "weekly-backup-d3"
    assert "seeded homelab/jupyterlab-work" in capsys.readouterr().out


def test_a_second_run_creates_nothing():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW])
    assert run(world) == 0
    first = len(world.creates())
    assert run(world) == 0
    assert len(world.creates()) == first


@pytest.mark.parametrize(
    "item",
    [
        volume("pvc-0002", "homelab/a", "default"),
        volume("pvc-0002", "homelab/a", "no-backup"),
        volume("pvc-0002", "homelab/a"),
    ],
    ids=["daily", "no-backup", "no-group"],
)
def test_a_volume_outside_the_weekly_shards_is_not_seeded(item):
    world = World([item])
    assert run(world) == 0
    assert world.creates() == []


def test_a_backup_cr_with_no_status_yet_counts_as_a_backup():
    in_flight = {"metadata": {"name": "x", "labels": {"backup-volume": "pvc-0001"}}}
    world = World([NEW], backups=[in_flight])
    assert run(world) == 0
    assert world.creates() == []


def test_a_seed_that_ended_in_error_is_retried_under_a_new_name():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW])
    assert run(world) == 0
    world.lists["backups"][-1]["status"] = {"volumeName": "pvc-0001", "state": "Error"}
    assert run(world) == 0
    retry = "seed-0001-20261220120000"
    assert list(world.snapshots) == ["seed-0001", retry]
    assert [b["metadata"]["name"] for b in world.lists["backups"]] == [
        "seed-0001",
        retry,
    ]
    creates = len(world.creates())
    assert run(world) == 0
    assert len(world.creates()) == creates


def test_a_failing_volume_waits_behind_one_never_tried():
    second = volume("pvc-0002", "homelab/other", "weekly-backup-d3")
    failed = backup("seed-0001", "pvc-0001", "2026-12-20T01:00:00Z")
    failed["status"]["state"] = "Error"
    world = World([NEW, second], backups=[failed])
    assert run(world) == 0
    assert list(world.snapshots) == ["seed-0002"]


@pytest.mark.parametrize(
    "targets",
    [[], [target("default", url="")], [target("default", available=False)]],
    ids=["absent", "disarmed", "unavailable"],
)
def test_an_unusable_target_holds_the_volume_and_says_why(targets, capsys):
    world = World([NEW], targets=targets)
    assert run(world) == 0
    assert world.creates() == []
    assert "disarmed or unavailable: homelab/jupyterlab-work" in capsys.readouterr().out


def test_one_volume_is_seeded_per_run_and_the_rest_wait(capsys):
    second = volume("pvc-0002", "homelab/other", "weekly-backup-d3")
    world = World([second, NEW])
    assert run(world) == 0
    assert list(world.snapshots) == ["seed-0001"]
    assert "waits for the next run: homelab/other" in capsys.readouterr().out


def test_the_daily_seed_cap_counts_seeds_started_in_the_last_24h(capsys):
    recent = [
        backup(f"seed-r{i}", f"pvc-r{i}", "2026-12-20T01:00:00Z") for i in range(4)
    ]
    world = World([NEW], backups=recent)
    assert run(world) == 0
    assert world.creates() == []
    assert "4 seeds already started in 24h" in capsys.readouterr().out

    old = [backup(f"seed-r{i}", f"pvc-r{i}", "2026-12-18T01:00:00Z") for i in range(4)]
    world = World([NEW], backups=old)
    assert run(world) == 0
    assert len(world.creates()) == 2


def test_a_run_finishes_a_seed_whose_snapshot_another_run_created():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW])
    world.snapshots["seed-0001"] = {}
    assert run(world) == 0
    assert world.lists["backups"][-1]["metadata"]["name"] == "seed-0001"


def test_a_snapshot_that_never_readies_fails_and_requests_no_backup(capsys):
    world = World([NEW], stuck={"seed-0001"})
    assert run(world) == 1
    assert ("POST", f"{BASE}/backups") not in world.creates()
    assert "was not ready" in capsys.readouterr().err


def test_a_stuck_seed_snapshot_holds_only_its_own_volume(capsys):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    second = volume("pvc-0002", "homelab/other", "weekly-backup-d3")
    world = World([NEW, second], stuck={"seed-0001"})
    world.snapshots["seed-0001"] = {}
    assert run(world) == 0
    assert world.lists["backups"][-1]["metadata"]["name"] == "seed-0002"
    out = capsys.readouterr().out
    assert "not ready: homelab/jupyterlab-work" in out


@pytest.mark.parametrize(
    "resource", ["volumes", "backups", "snapshots", "backuptargets", "recurringjobs"]
)
def test_a_failed_list_creates_nothing_and_fails_the_run(resource):
    world = World([NEW])
    world.fail[("GET", f"{BASE}/{resource}")] = 403
    assert run(world) == 1
    assert world.creates() == []


def test_a_refused_create_fails_the_run():
    world = World([NEW])
    world.fail[("POST", f"{BASE}/snapshots")] = 403
    assert run(world) == 1


def test_the_names_are_the_ones_the_backup_readers_use():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#How the tag is built: its own Flux tag, one builder, and a shared seed module
    assert ls.LABEL_PREFIX == longhorn_backups.GROUP_LABEL_PREFIX
    assert ls.WEEKLY_SHARD_PREFIX == longhorn_backups.WEEKLY_SHARD_PREFIX
    assert ls.B2_TARGET == longhorn_backups.B2_TARGET


def test_the_configmap_ships_the_script_and_its_modules_byte_for_byte():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#How the tag is built: its own Flux tag, one builder, and a shared seed module
    (configmap,) = yaml_fast.safe_load_all(
        render_role_template("longhorn-seed", "configmap.yaml")
    )
    data = as_object(as_object(configmap, "configmap.yaml")["data"], "data")
    files = K8S_ROLES / "longhorn-seed" / "files"
    assert data["longhorn_seed.py"] == (files / "longhorn_seed.py").read_text()
    assert data["seed_backup.py"] == (files / "seed_backup.py").read_text()
    for name in ("flux_job_connect.py", "flux_job_kube.py"):
        assert data[name] == (JOB_FILES / name).read_text()
