"""The longhorn-reconcile script against a fixture API server.

`World` answers the script's reads from dicts, applies its merge patches the way the API server
does, and records every call. The label cases are a transition table with the
label strings typed out here: an expectation built from the script's own constants
would follow a rename and pass, and a one-byte change in a live label drops the volume out of
its RecurringJob with nothing failing.

The CronJob's RBAC against these calls is in
tests/k8s/rbac/test_rbac_against_rest_script.py, and the render in test_longhorn_reconcile_render.py.

Run: uv run pytest k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile.py
"""

import json

import longhorn_reconcile as lr
import pytest
from _reconcile_world import (
    NS,
    P,
    PVC_CLASS,
    TIERS,
    VOLUMES,
    World,
    _pvc,
    _volume,
)


@pytest.fixture
def env(tmp_path):
    tiers = tmp_path / "tiers.json"
    tiers.write_text(json.dumps(TIERS))
    return {
        "RECONCILE_NAMESPACE": NS,
        "RECONCILE_TIERS_FILE": str(tiers),
    }


TRIM = "recurring-job.longhorn.io/trim"


def _groups(world, name):
    labels = world.volumes[name]["metadata"]["labels"]
    return {k.removeprefix(P) for k in labels if k.startswith(P)}


def _world(*volumes):
    return World(list(volumes), [_pvc(c, k) for c, k in PVC_CLASS.items()])


# (claim, group labels before) -> group labels after. test_longhorn_reconcile_labels.py holds
# the rule over every other start.
TRANSITIONS = [
    pytest.param(
        "homelab/crowdsec-db", ["default"], ["no-backup"], id="no-backup-listed"
    ),
    pytest.param(
        "homelab/sonarr-config", ["default"], ["weekly-backup-d3"], id="weekly-listed"
    ),
    pytest.param("homelab/traefik-acme", ["no-backup"], ["default"], id="r2-listed"),
    pytest.param(
        "homelab/prometheus-data", ["default"], ["no-backup"], id="no-backup-class"
    ),
    pytest.param(
        "homelab/authelia-config",
        [],
        ["default"],
        id="new-claim-with-no-label-is-daily",
    ),
    pytest.param(
        "homelab/authelia-config",
        ["weekly-backup-d2"],
        ["weekly-backup-d2"],
        id="unlisted-claim-keeps-its-shard",
    ),
    pytest.param(
        "homelab/authelia-config",
        ["no-backup"],
        ["no-backup"],
        id="unlisted-claim-stays-in-no-backup",
    ),
    pytest.param(
        "homelab/recover-file",
        ["no-backup"],
        ["no-backup"],
        id="static-claim-stays-in-no-backup",
    ),
    pytest.param("homelab/recover-file", [], [], id="static-claim-gains-no-group"),
    pytest.param(
        "homelab/gone",
        ["default"],
        ["default"],
        id="listed-claim-the-pvc-list-lacks-is-left-alone",
    ),
]


@pytest.mark.parametrize(("claim", "before", "after"), TRANSITIONS)
def test_each_group_transition_writes_the_live_labels(claim, before, after, env):
    extra = {"longhorn.io/other": "kept", TRIM: "enabled"}
    world = _world(_volume("pvc-1", claim, *before, extra=extra))
    assert lr.main([], env, world) == 0
    labels = world.volumes["pvc-1"]["metadata"]["labels"]
    assert _groups(world, "pvc-1") == set(after)
    assert all(v == "enabled" for k, v in labels.items() if k.startswith(P))
    assert labels["longhorn.io/other"] == "kept"
    # One merge patch per changed volume, and none when it already sits where it belongs.
    assert len(world.writes()) == (0 if before == after else 1)


@pytest.mark.parametrize(
    ("claim", "labelled"),
    [
        pytest.param("homelab/authelia-config", True, id="detached"),
        pytest.param("homelab/recover-file", False, id="static-claim"),
    ],
)
def test_the_trim_label_goes_on_every_volume_the_rule_covers(claim, labelled, env):
    world = _world(_volume("pvc-1", claim, "default", state="detached"))
    assert lr.main([], env, world) == 0
    assert (TRIM in world.volumes["pvc-1"]["metadata"]["labels"]) is labelled


@pytest.mark.parametrize("claim", ["homelab/sonarr-config", "homelab/traefik-acme"])
def test_a_claim_listed_for_a_backup_on_the_no_backup_class_fails_the_run_and_is_left_alone(
    claim, env, capsys
):
    classes = {**PVC_CLASS, claim: "longhorn-nobackup"}
    world = World(
        [
            _volume("pvc-1", claim, "default"),
            _volume("pvc-2", "homelab/crowdsec-db", "default"),
        ],
        [_pvc(c, k) for c, k in classes.items()],
    )
    assert lr.main([], env, world) == 1
    assert world.writes() == [("PATCH", f"{VOLUMES}/pvc-2")]
    err = capsys.readouterr().err
    assert claim in err and "k8s/services.yml" in err


def test_a_second_run_changes_nothing(env, capsys):
    """`homelab/rerun-safe` names this test: the gate Job's second run reads and writes nothing."""
    world = _world(
        _volume("pvc-1", "homelab/crowdsec-db", "default"),
        _volume("pvc-2", "homelab/authelia-config"),
        _volume("pvc-3", "homelab/radarr-config", "default"),
        _volume("pvc-4", "homelab/sonarr-config", "default", target="r2"),
        _volume("pvc-5", "homelab/traefik-acme", "default", target=""),
        _volume("pvc-6", "homelab/authelia-config", "weekly-backup-d2", target="r2"),
        _volume("pvc-7", "homelab/sonarr-config", "no-backup"),
        _volume("pvc-8", "homelab/recover-file", "no-backup"),
    )
    assert lr.main([], env, world) == 0
    # One patch for each volume the rule covers, and none for the static claim.
    assert len(world.writes()) == 7
    first = len(world.calls)
    assert lr.main([], env, world) == 0
    assert [c for c in world.calls[first:] if c[0] == "PATCH"] == []
    assert "0 volume change(s)" in capsys.readouterr().out


def test_the_group_labels_are_the_live_ones():
    """A one-byte change drops a volume out of its RecurringJob, so each label is typed out."""
    prefix = "recurring-job-group.longhorn.io/"
    assert lr.group_label(lr.DEFAULT_GROUP) == f"{prefix}default"
    assert lr.group_label(lr.NO_BACKUP_GROUP) == f"{prefix}no-backup"
    assert lr.group_label(lr.weekly_shard_group(6)) == f"{prefix}weekly-backup-d6"
    assert len(lr.SHARDS) == 7


TARGET_TRANSITIONS = [
    pytest.param(
        "homelab/traefik-acme", "default", "r2", id="listed-claim-moves-to-r2"
    ),
    pytest.param("homelab/traefik-acme", "", "r2", id="listed-claim-with-no-target"),
    pytest.param("homelab/traefik-acme", "r2", "r2", id="listed-claim-already-on-r2"),
    pytest.param(
        "homelab/sonarr-config", "r2", "default", id="weekly-listed-claim-leaves-r2"
    ),
    pytest.param(
        "homelab/authelia-config", "r2", "r2", id="unlisted-claim-stays-on-r2"
    ),
    pytest.param(
        "homelab/authelia-config", "default", "default", id="unlisted-claim-on-b2"
    ),
    pytest.param("homelab/authelia-config", "", "", id="blank-target-stays-blank"),
    pytest.param(
        "homelab/authelia-config", "other", "other", id="unknown-target-is-not-ours"
    ),
]


@pytest.mark.parametrize(("claim", "before", "after"), TARGET_TRANSITIONS)
def test_each_target_transition_writes_the_live_target_name(claim, before, after, env):
    group = "weekly-backup-d3" if claim == "homelab/sonarr-config" else "default"
    volume = _volume("pvc-1", claim, group, extra={TRIM: "enabled"}, target=before)
    world = _world(volume)
    assert lr.main([], env, world) == 0
    assert world.volumes["pvc-1"]["spec"]["backupTargetName"] == after
    assert len(world.writes()) == (0 if before == after else 1)


def test_a_claim_moved_from_the_weekly_to_the_r2_list_moves_group_and_target(env):
    volume = _volume(
        "pvc-1", "homelab/traefik-acme", "weekly-backup-d2", target="default"
    )
    world = _world(volume)
    assert lr.main([], env, world) == 0
    assert _groups(world, "pvc-1") == {"default"}
    assert world.volumes["pvc-1"]["spec"]["backupTargetName"] == "r2"


TIER_SINCE = "homelab/tier-since"
RUN_AT = "2026-11-20T18:34:00Z"


@pytest.mark.parametrize(
    ("claim", "group", "target"),
    [
        pytest.param("homelab/sonarr-config", "default", None, id="group-move"),
        pytest.param(
            "homelab/sonarr-config", "no-backup", None, id="nobackup-to-shard"
        ),
        pytest.param("homelab/traefik-acme", "default", "default", id="target-move"),
        pytest.param(
            "homelab/traefik-acme", "weekly-backup-d2", None, id="shard-to-daily"
        ),
    ],
)
def test_a_tier_move_stamps_when_the_volume_joined_its_tier(claim, group, target, env):
    """longhorn-backup-health anchors a moved volume's grace to this stamp, not to creation."""
    world = World(
        [_volume("pvc-1", claim, group, target=target)],
        [_pvc(c, k) for c, k in PVC_CLASS.items()],
    )
    assert lr.main([], env, world, now=RUN_AT) == 0
    assert world.volumes["pvc-1"]["metadata"]["annotations"][TIER_SINCE] == RUN_AT
    assert len(world.writes()) == 1


def test_a_patch_that_moves_no_tier_stamps_nothing(env):
    """An explicit `default` on an unlabelled volume keeps it in the daily tier."""
    volume = _volume("pvc-1", "homelab/authelia-config")
    world = World([volume], [_pvc(c, k) for c, k in PVC_CLASS.items()])
    assert lr.main([], env, world, now=RUN_AT) == 0
    assert len(world.writes()) == 1
    assert f"{P}default" in world.volumes["pvc-1"]["metadata"]["labels"]
    assert TIER_SINCE not in world.volumes["pvc-1"]["metadata"].get("annotations", {})


def test_a_failed_read_writes_nothing(env, capsys):
    world = World(
        [_volume("pvc-1", "homelab/crowdsec-db", "default")],
        [_pvc(c, k) for c, k in PVC_CLASS.items()],
    )
    world.fail[("GET", "/api/v1/persistentvolumeclaims")] = 403
    assert lr.main([], env, world) == 1
    assert world.writes() == []
    assert "listing PVCs answered HTTP 403: refused" in capsys.readouterr().err


def test_a_refused_label_patch_fails_the_run_naming_the_volume(env, capsys):
    world = World(
        [_volume("pvc-1", "homelab/crowdsec-db", "default")],
        [_pvc(c, k) for c, k in PVC_CLASS.items()],
    )
    world.fail[("PATCH", f"{VOLUMES}/pvc-1")] = 400
    assert lr.main([], env, world) == 1
    assert "patching volume pvc-1 answered HTTP 400" in capsys.readouterr().err


def test_report_only_prints_the_plan_and_writes_nothing(env, capsys):
    world = World(
        [_volume("pvc-1", "homelab/crowdsec-db", "default")],
        [_pvc(c, k) for c, k in PVC_CLASS.items()],
    )
    assert lr.main(["--report-only"], env, world) == 0
    assert world.writes() == []
    out = capsys.readouterr().out
    assert (
        "would patch volume pvc-1 (homelab/crowdsec-db): default- no-backup=enabled"
        in out
    )
    assert "1 volume change(s) planned" in out


def _tiers(tmp_path, doc):
    path = tmp_path / "tiers.json"
    path.write_text(json.dumps(doc))
    return path


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ({**TIERS, "weekly": {"homelab/a": 7}}, "not 0-6"),
        ({**TIERS, "weekly": {"homelab/a": True}}, "not 0-6"),
        ({**TIERS, "weekly": ["homelab/a"]}, "must map a claim to its shard"),
        ({**TIERS, "nobackup": "homelab/a"}, "must be lists"),
        ({**TIERS, "nobackup": ["homelab/sonarr-config"]}, "on two tier lists"),
        ({**TIERS, "r2": ["homelab/sonarr-config"]}, "on two tier lists"),
        ({**TIERS, "r2": ["homelab/crowdsec-db"]}, "on two tier lists"),
        ([], "not a JSON object"),
    ],
)
def test_a_tier_document_the_run_cannot_act_on_is_refused(tmp_path, doc, message):
    with pytest.raises(lr.Failed, match=message):
        lr.load_tiers(_tiers(tmp_path, doc))


def test_an_unreadable_tier_file_is_refused(tmp_path):
    with pytest.raises(lr.Failed, match="tier file"):
        lr.load_tiers(tmp_path / "absent.json")
