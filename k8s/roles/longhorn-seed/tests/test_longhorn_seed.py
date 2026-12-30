"""The longhorn-seed script against a fixture API server, and the ConfigMap that ships it.

The CronJob's RBAC against these calls is in tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py,
and the plan's properties in test_longhorn_seed_properties.py.

Run: uv run pytest k8s/roles/longhorn-seed/tests/test_longhorn_seed.py
"""

from datetime import UTC, datetime, timedelta

import longhorn_seed as ls
import pytest
from _seed_world import BASE, World, backup, target, volume

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
NEW = volume("pvc-0001", "homelab/jupyterlab-work", "weekly-backup-d3")
OTHER = volume("pvc-0002", "homelab/other", "weekly-backup-d3")


def run(world: World) -> int:
    return ls.main([], world, NOW, sleep=lambda _: None)


def hours_ago(hours: int) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def stuck_snapshot(volume_name: str) -> dict:
    return {"spec": {"volume": volume_name}}


def test_a_new_weekly_volume_gets_a_labelled_snapshot_then_backup(capsys):
    world = World([NEW])
    assert run(world) == 0
    assert world.creates() == [
        ("POST", f"{BASE}/snapshots"),
        ("POST", f"{BASE}/backups"),
    ]
    (snapshot,) = world.snapshots.values()
    assert snapshot["metadata"]["name"] == "seed-0001-20261220"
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


@pytest.mark.parametrize("age_h, creates", [(157, 0), (175, 2)])
def test_a_weekly_copy_is_repeated_once_it_is_older_than_174_hours(age_h, creates):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW], backups=[backup("backup-a", "pvc-0001", hours_ago(age_h))])
    assert run(world) == 0
    assert len(world.creates()) == creates
    assert run(world) == 0
    assert len(world.creates()) == creates


def test_the_age_is_the_snapshots_and_not_the_backup_crs():
    synced = backup("backup-a", "pvc-0001", hours_ago(1))
    synced["status"]["snapshotCreatedAt"] = hours_ago(200)
    world = World([NEW], backups=[synced])
    assert run(world) == 0
    assert len(world.creates()) == 2


@pytest.mark.parametrize(
    "in_flight",
    [
        backup("x", "pvc-0001", hours_ago(1), state="InProgress"),
        {"metadata": {"name": "x", "labels": {"backup-volume": "pvc-0001"}}},
    ],
    ids=["running", "no status yet"],
)
def test_a_running_backup_holds_a_repeat_back(in_flight):
    old = backup("backup-a", "pvc-0001", hours_ago(200))
    world = World([NEW], backups=[old, in_flight])
    assert run(world) == 0
    assert world.creates() == []


def test_a_detached_volume_is_picked():
    detached = volume("pvc-0001", "homelab/valheim-config", "weekly-backup-d3")
    detached["status"]["state"] = "detached"
    world = World([detached], backups=[backup("a", "pvc-0001", hours_ago(175))])
    assert run(world) == 0
    assert len(world.creates()) == 2


def test_an_old_snapshot_name_is_never_reused():
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW], backups=[backup("seed-0001", "pvc-0001", hours_ago(175))])
    world.snapshots["seed-0001"] = stuck_snapshot("pvc-0001")
    assert run(world) == 0
    assert world.lists["backups"][-1]["spec"]["snapshotName"] == "seed-0001-20261220"


def test_a_failure_today_holds_every_volume_on_that_target(capsys):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    failed = backup("backup-a", "pvc-0001", "2026-12-20T00:30:00Z", state="Error")
    world = World([NEW, OTHER], backups=[failed])
    assert run(world) == 0
    assert world.creates() == []
    assert "ended in Error today (UTC): homelab/other, " in capsys.readouterr().out


@pytest.mark.parametrize(
    "created, target_name",
    [("2026-12-19T23:59:00Z", "default"), ("2026-12-20T00:30:00Z", "r2")],
    ids=["yesterday", "another target"],
)
def test_another_days_or_targets_failure_holds_nothing(created, target_name):
    failed = backup(
        "backup-a", "pvc-0001", created, state="Error", target_name=target_name
    )
    world = World([NEW], backups=[failed])
    assert run(world) == 0
    assert world.lists["backups"][-1]["metadata"]["name"] == "seed-0001-20261220"


def test_a_failing_volume_waits_behind_one_that_has_not_failed():
    failed = backup("x", "pvc-0001", "2026-12-19T01:00:00Z", state="Error")
    world = World([NEW, OTHER], backups=[failed])
    assert run(world) == 0
    assert list(world.snapshots) == ["seed-0002-20261220"]


def test_a_failure_older_than_the_last_good_backup_does_not_count():
    records = [
        backup("x", "pvc-0001", hours_ago(400), state="Error"),
        backup("a", "pvc-0001", hours_ago(300)),
        backup("b", "pvc-0002", hours_ago(200)),
    ]
    world = World([NEW, OTHER], backups=records)
    assert run(world) == 0
    assert list(world.snapshots) == ["seed-0001-20261220"]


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
    world = World([OTHER, NEW])
    assert run(world) == 0
    assert list(world.snapshots) == ["seed-0001-20261220"]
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
    world.snapshots["seed-0001-20261220"] = {}
    assert run(world) == 0
    assert world.lists["backups"][-1]["metadata"]["name"] == "seed-0001-20261220"


def test_a_snapshot_that_never_readies_fails_and_requests_no_backup(capsys):
    world = World([NEW], stuck={"seed-0001-20261220"})
    assert run(world) == 1
    assert ("POST", f"{BASE}/backups") not in world.creates()
    assert "was not ready" in capsys.readouterr().err


def test_a_stuck_seed_snapshot_holds_only_its_own_volume(capsys):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    world = World([NEW, OTHER], stuck={"seed-0001-20261219"})
    world.snapshots["seed-0001-20261219"] = stuck_snapshot("pvc-0001")
    assert run(world) == 0
    assert world.lists["backups"][-1]["metadata"]["name"] == "seed-0002-20261220"
    out = capsys.readouterr().out
    assert "not ready: homelab/jupyterlab-work" in out


def test_a_pruned_seed_snapshot_longhorn_has_not_purged_holds_nothing():
    world = World([NEW], stuck={"seed-0001-20261213"})
    pruned = stuck_snapshot("pvc-0001") | {"status": {"markRemoved": True}}
    world.snapshots["seed-0001-20261213"] = pruned
    assert run(world) == 0
    assert len(world.creates()) == 2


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
