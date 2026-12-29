"""The snapshot-limit step of longhorn-reconcile: which volume it writes, and what it writes.

The fixtures are in _reconcile_world.py; the tier steps are in test_longhorn_reconcile.py.

Run: uv run pytest k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_limit.py
"""

import json

import longhorn_reconcile as lr
import pytest
from _reconcile_world import NS, TIERS, VOLUMES, World, _pvc, _volume

CLAIM = "homelab/jellyfin-config"
GIB = 1024**3


@pytest.fixture
def env(tmp_path):
    tiers = tmp_path / "tiers.json"
    tiers.write_text(json.dumps(TIERS))
    return {
        "RECONCILE_NAMESPACE": NS,
        "RECONCILE_TIERS_FILE": str(tiers),
        "RECONCILE_SNAPSHOT_LIMIT_CLAIMS": CLAIM,
    }


def _limits(world: World) -> dict[str, str | None]:
    return {
        name: volume.get("spec", {}).get("snapshotMaxSize")
        for name, volume in world.volumes.items()
    }


@pytest.mark.parametrize("size", [8 * GIB, 64 * GIB], ids=["8Gi", "64Gi"])
def test_only_the_volume_bound_to_a_listed_claim_takes_twice_its_size(size, env):
    """`pvc-old` served the same claim before and still says so in its status."""
    # fact: k8s/roles/jellyfin/CLAUDE.md#The snapshot cap is deliberately loose and derived from the PVC size; keep the pre-apply snapshot armed
    world = World(
        [
            _volume("pvc-jf", CLAIM, "default", size=size, limit="0"),
            _volume("pvc-old", CLAIM, "default", size=size, limit="0"),
            _volume("pvc-capped", "homelab/orphan", size=size, limit="999"),
            _volume("pvc-open", "homelab/authelia-config", size=size),
        ],
        [
            _pvc(CLAIM, "longhorn", volume="pvc-jf"),
            _pvc("homelab/orphan", "longhorn", volume="pvc-capped"),
            _pvc("homelab/authelia-config", "longhorn", volume="pvc-open"),
        ],
    )
    assert lr.main([], env, world) == 0
    assert _limits(world) == {
        "pvc-jf": str(2 * size),
        "pvc-old": "0",
        "pvc-capped": "999",
        "pvc-open": None,
    }
    assert world.writes() == [("PATCH", f"{VOLUMES}/pvc-jf")]


def test_a_refused_limit_blocks_no_tier_change_and_fails_the_run(env, capsys):
    """`pvc-a` needs a tier move and a limit, and `pvc-b` a tier move after it."""
    world = World(
        [
            _volume("pvc-a", CLAIM, "weekly-backup-d2", size=8, limit="0"),
            _volume("pvc-b", "homelab/crowdsec-db", "default"),
        ],
        [_pvc(CLAIM, "longhorn", volume="pvc-a")],
    )
    world.refuse_limit = True
    assert lr.main([], env, world) == 1
    assert _limits(world)["pvc-a"] == "0"
    assert world.writes() == [
        ("PATCH", f"{VOLUMES}/pvc-a"),
        ("PATCH", f"{VOLUMES}/pvc-b"),
        ("PATCH", f"{VOLUMES}/pvc-a"),
    ]
    out, err = capsys.readouterr()
    assert "patched volume pvc-a (homelab/jellyfin-config): default=enabled" in out
    assert "patched volume pvc-b (homelab/crowdsec-db): default-" in out
    assert "setting the snapshot limit of volume pvc-a answered HTTP 400" in err


@pytest.mark.parametrize(
    "volume_name", [None, "pvc-gone"], ids=["unbound", "no-volume"]
)
def test_a_listed_claim_with_no_volume_is_reported_and_writes_nothing(
    volume_name, env, capsys
):
    world = World([], [_pvc(CLAIM, "longhorn", volume=volume_name)])
    assert lr.main([], env, world) == 0
    assert world.writes() == []
    assert f"no volume is bound to {CLAIM}, nothing set" in capsys.readouterr().out


def test_report_only_prints_the_limit_and_writes_nothing(env, capsys):
    world = World(
        [_volume("pvc-jf", CLAIM, "weekly-backup-d1", size=8, limit="0")],
        [_pvc(CLAIM, "longhorn", volume="pvc-jf")],
    )
    assert lr.main(["--report-only"], env, world) == 0
    assert world.writes() == []
    assert (
        "would patch volume pvc-jf (homelab/jellyfin-config): snapshotMaxSize=16"
        in (capsys.readouterr().out)
    )
