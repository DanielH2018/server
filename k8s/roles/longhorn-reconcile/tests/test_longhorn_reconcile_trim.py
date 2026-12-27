"""The trim arm of the longhorn-reconcile script (H2.2a), against the fixture API server.

The arm puts the per-job label `recurring-job.longhorn.io/trim` on a volume that is attached and
has a Running ReplicaSet or StatefulSet workload, for every such volume, and sets the `default`
group explicitly on a daily-tier volume that gains the label. The label strings are typed out
here, as in test_longhorn_reconcile.py: an expectation built from the script's constants would
follow a rename and pass.

Run: uv run pytest k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_trim.py
"""

import json

import longhorn_reconcile as lr
import pytest
from _reconcile_world import NS, P, PVC_CLASS, TIERS, World, _pvc, _volume

TRIM = "recurring-job.longhorn.io/trim"
RUNNING_RS = (("ReplicaSet", "Running"),)


def _env(tmp_path, tiers):
    path = tmp_path / "tiers.json"
    path.write_text(json.dumps(tiers))
    return {"RECONCILE_NAMESPACE": NS, "RECONCILE_TIERS_FILE": str(path)}


def _world(*volumes):
    return World(list(volumes), [_pvc(c, k) for c, k in PVC_CLASS.items()])


def _groups(world, name):
    labels = world.volumes[name]["metadata"]["labels"]
    return {k.removeprefix(P) for k in labels if k.startswith(P)}


def _trimmed(world):
    return sorted(
        n for n, v in world.volumes.items() if TRIM in v["metadata"]["labels"]
    )


@pytest.mark.parametrize(
    ("state", "workloads", "joins"),
    [
        pytest.param("attached", RUNNING_RS, True, id="attached-replicaset"),
        pytest.param(
            "attached", (("StatefulSet", "Running"),), True, id="attached-statefulset"
        ),
        pytest.param("detached", RUNNING_RS, False, id="detached"),
        pytest.param("attached", (("Job", "Running"),), False, id="cronjob-job-only"),
        pytest.param(
            "attached", (("ReplicaSet", "Failed"),), False, id="replicaset-not-running"
        ),
        pytest.param("attached", (), False, id="scaled-to-zero-no-workload"),
        pytest.param(None, RUNNING_RS, False, id="no-state-read"),
    ],
)
def test_the_trim_rule_reads_state_and_a_running_replicaset_or_statefulset(
    state, workloads, joins, tmp_path
):
    volume = _volume(
        "pvc-1", "homelab/traefik-acme", "default", state=state, workloads=workloads
    )
    world = _world(volume)
    assert lr.main([], _env(tmp_path, TIERS), world) == 0
    assert (TRIM in world.volumes["pvc-1"]["metadata"]["labels"]) is joins


# (claim, group labels before) -> group labels after a run that gives the volume the trim label.
DEFAULT_ARM = [
    pytest.param("homelab/traefik-acme", [], ["default"], id="no-group-gains-default"),
    pytest.param("homelab/traefik-acme", ["default"], ["default"], id="has-default"),
    pytest.param(
        "homelab/crowdsec-db",
        ["no-backup"],
        ["no-backup"],
        id="nobackup-never-gains-default",
    ),
    pytest.param(
        "homelab/sonarr-config",
        ["weekly-backup-d3"],
        ["weekly-backup-d3"],
        id="weekly-shard-never-gains-default",
    ),
    pytest.param(
        "homelab/crowdsec-db",
        [],
        ["no-backup"],
        id="nobackup-listed-claim-with-no-group-moves-to-nobackup",
    ),
]


@pytest.mark.parametrize(("claim", "before", "after"), DEFAULT_ARM)
def test_default_is_set_only_on_a_daily_tier_volume_that_gains_the_trim_label(
    claim, before, after, tmp_path
):
    world = _world(
        _volume("pvc-1", claim, *before, state="attached", workloads=RUNNING_RS)
    )
    assert lr.main([], _env(tmp_path, TIERS), world) == 0
    assert world.volumes["pvc-1"]["metadata"]["labels"][TRIM] == "enabled"
    assert _groups(world, "pvc-1") == set(after)
    assert len(world.writes()) == 1


def test_the_label_leaves_a_volume_the_rule_no_longer_admits(tmp_path):
    scaled_down = _volume(
        "pvc-a",
        "homelab/traefik-acme",
        "default",
        extra={TRIM: "enabled"},
        state="attached",
        workloads=(),
    )
    detached = _volume(
        "pvc-b",
        "homelab/authelia-config",
        "default",
        extra={TRIM: "enabled"},
        state="detached",
        workloads=RUNNING_RS,
    )
    world = _world(scaled_down, detached)
    assert lr.main([], _env(tmp_path, TIERS), world) == 0
    assert _trimmed(world) == []
    # The group label stays: only the trim label moves.
    assert _groups(world, "pvc-a") == {"default"}


def test_a_second_run_with_the_trim_arm_changes_nothing(tmp_path, capsys):
    # fact: k8s/roles/longhorn-reconcile/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    running = {"state": "attached", "workloads": RUNNING_RS}
    world = _world(
        # TIERS routes this claim to r2, so the target arm has nothing to write.
        _volume("pvc-a", "homelab/traefik-acme", "default", target="r2", **running),
        _volume("pvc-b", "homelab/authelia-config", **running),
    )
    env = _env(tmp_path, TIERS)
    assert lr.main([], env, world) == 0
    assert _trimmed(world) == ["pvc-a", "pvc-b"]
    assert len(world.writes()) == 2
    first = len(world.calls)
    assert lr.main([], env, world) == 0
    assert [c for c in world.calls[first:] if c[0] == "PATCH"] == []
    assert _groups(world, "pvc-b") == {"default"}
