"""`runbook_gates.py longhorn-upgrade` against a fake kubectl: each gate's clean/flagged pair, the stop
order, and the exit code naming the gate.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_longhorn_upgrade.py
"""

import io
from datetime import UTC, datetime

import pytest
from _gates_fakes import BOTH_ARMED, failing_read, fake_tools, raw, target
from deploy_tools.runbook_gates_lib import longhorn_upgrade as gates
from lib import yaml_fast
from lib.json_types import as_object

import k3s_gates

NOW = 1_800_000_000.0
DAY = 86400.0
HOUR = 3600.0
ENGINE = "longhornio/longhorn-engine:v1.12.1"


def _rfc3339(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _volume(
    name: str,
    state: str = "attached",
    robustness: str = "healthy",
    group: str = "default",
    claim: str = "",
    target_name: str = "default",
) -> dict:
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": "2026-08-01T00:00:00Z",
            "labels": {f"recurring-job-group.longhorn.io/{group}": "enabled"},
        },
        "spec": {"backupTargetName": target_name},
        "status": {
            "state": state,
            "robustness": robustness,
            "kubernetesStatus": {"namespace": "homelab", "pvcName": claim or name},
        },
    }


def _backup(volume: str, at: float, state: str = "Completed", name: str = "") -> dict:
    return {
        "metadata": {
            "name": name or f"backup-{volume}-{state}",
            "creationTimestamp": _rfc3339(at),
            "labels": {"backup-volume": volume},
        },
        "status": {
            "state": state,
            "volumeName": volume,
            "snapshotCreatedAt": _rfc3339(at),
        },
    }


def _engine(image: str, state: str = "deployed", refs: int = 0) -> dict:
    return {
        "metadata": {"name": image.rsplit(":", 1)[-1]},
        "spec": {"image": image},
        "status": {"state": state, "refCount": refs},
    }


SETTLED_VOLUMES = {"items": [_volume("pvc-a"), _volume("pvc-b", "detached", "unknown")]}
GOOD_BACKUPS = [_backup("pvc-a", NOW - DAY), _backup("pvc-b", NOW - DAY)]
ONE_ENGINE = {"items": [_engine(ENGINE, refs=176)]}

CM_ARGS = ("-n", "homelab", *gates.drill_stamps.CONFIGMAP_GET_ARGS)


def _stamps(data: dict) -> dict:
    """The drill's stamp ConfigMap as `kubectl get -o json` prints it."""
    return {
        "kind": "ConfigMap",
        "metadata": {"name": gates.drill_stamps.CONFIGMAP},
        "data": data,
    }


def _tools(
    targets=BOTH_ARMED,
    volumes=SETTLED_VOLUMES,
    backups=GOOD_BACKUPS,
    engines=ONE_ENGINE,
    default_engine=ENGINE,
    now=NOW,
    stamps=None,
):
    """`stamps` is the stamp ConfigMap's data, a drill that passed a day before `now` by default."""
    data = {"last-success": f"{int(now - DAY)}"} if stamps is None else stamps
    return fake_tools(
        {
            CM_ARGS: _stamps(data),
            gates.TARGETS_ARGS: targets,
            gates.VOLUMES_ARGS: volumes,
            gates.BACKUPS_ARGS: {"items": backups},
            raw(k3s_gates.VOLUMES_PATH): volumes,
            gates.ENGINE_IMAGES_ARGS: engines,
            gates.DEFAULT_ENGINE_ARGS: {"value": default_engine},
        }
    )


def _run(now=NOW, **cluster):
    out = io.StringIO()
    code = gates.run_gates(tools=_tools(now=now, **cluster), now=now, out=out)
    return code, out.getvalue()


# Gate 1: every backed-up volume has a good copy

# The three weekly volumes whose backups Backblaze refused, and one healthy daily volume, as the
# cluster listed them just after the last refused run.
REFUSED_AT = datetime(2026, 12, 27, 5, 31, tzinfo=UTC).timestamp()
_REFUSED = {
    "n8n-data": ("04:30:06", "04:52:54", "05:23:16"),
    "livesync-data": ("04:37:42", "05:00:30", "05:15:41"),
    "code-server-workspace": ("04:45:18", "05:08:05", "05:30:52"),
}


def _at(stamp: str) -> float:
    return datetime.fromisoformat(f"{stamp}+00:00").timestamp()


def test_the_backup_list_of_a_refused_night_is_flagged_naming_the_three_volumes():
    volumes = [
        _volume(f"pvc-{claim}", group="weekly-backup-d0", claim=claim)
        for claim in _REFUSED
    ] + [_volume("pvc-ha", claim="home-assistant-config", target_name="r2")]
    backups = [_backup("pvc-ha", _at("2026-12-27T03:30:22"))]
    for claim, failures in _REFUSED.items():
        backups.append(_backup(f"pvc-{claim}", _at("2026-12-20T04:30:30")))
        backups += [
            _backup(
                f"pvc-{claim}",
                _at(f"2026-12-27T{time}"),
                "Error",
                f"backup-{claim}-{time}",
            )
            for time in failures
        ]

    code, out = _run(now=REFUSED_AT, volumes={"items": volumes}, backups=backups)

    assert code == 1, out
    refused = {line.split(":")[0].strip() for line in out.splitlines()[1:-1]}
    assert refused == {f"homelab/{claim}" for claim in _REFUSED}, out


@pytest.mark.parametrize(
    ("cluster", "says"),
    [
        pytest.param(
            {
                "targets": {
                    "items": [
                        BOTH_ARMED["items"][0],
                        target("r2", "s3://bucket@auto/longhorn", False),
                    ]
                }
            },
            "backup target r2 unavailable",
            id="a-target-marked-unavailable",
        ),
        pytest.param(
            {"targets": {"items": [BOTH_ARMED["items"][0]]}},
            "backup target r2 is not in the cluster",
            id="no-r2-target",
        ),
        pytest.param(
            {
                "targets": {
                    "items": [target("default", "", False), BOTH_ARMED["items"][1]]
                }
            },
            "homelab/pvc-a: its backup target default is disarmed",
            id="a-volume-on-a-disarmed-target",
        ),
        pytest.param(
            {"backups": [GOOD_BACKUPS[0], _backup("pvc-b", NOW - 31 * HOUR)]},
            "homelab/pvc-b: the newest completed backup is 31h old (daily limit 30h)",
            id="a-stale-copy",
        ),
        pytest.param(
            {"backups": [GOOD_BACKUPS[0]]},
            "homelab/pvc-b: no completed backup",
            id="no-copy",
        ),
        pytest.param(
            {"backups": [*GOOD_BACKUPS, _backup("pvc-b", NOW - HOUR, "InProgress")]},
            "homelab/pvc-b: backup backup-pvc-b-InProgress is still running",
            id="a-running-backup",
        ),
        pytest.param(
            {"volumes": {"items": [_volume("pvc-a", group="no-backup")]}},
            "no volume is in a backup tier",
            id="nothing-in-a-tier",
        ),
        pytest.param(
            {"stamps": {"last-success": f"{int(NOW - 4 * DAY)}"}},
            "last successful restore drill was 4d ago (limit 3d)",
            id="a-stale-restore-drill",
        ),
        pytest.param(
            {"stamps": {}},
            "no restore drill has ever succeeded",
            id="no-restore-drill-at-all",
        ),
    ],
)
def test_anything_short_of_a_good_copy_is_flagged(cluster, says):
    code, out = _run(**cluster)
    assert code == 1, out
    assert says in out, out


def test_a_disarmed_target_with_no_volume_on_it_is_clean():
    targets = {"items": [BOTH_ARMED["items"][0], target("r2", "", False)]}
    code, out = _run(targets=targets)
    assert code == 0, out


def test_the_limits_are_backup_healths_own():
    """One source for the thresholds: the defaults the backup-health cron is rendered from."""
    defaults: dict = as_object(
        yaml_fast.safe_load(gates.K3S_HOST_CHECKS_DEFAULTS.read_text()),
        "k3s host checks defaults",
    )
    limits = gates.backup_limits()
    assert (limits.max_age_s, limits.weekly_max_age_s, limits.drill_max_age_days) == (
        defaults["k3s_longhorn_backup_max_age_hours"] * HOUR,
        defaults["k3s_longhorn_weekly_backup_max_age_hours"] * HOUR,
        defaults["k3s_longhorn_restore_drill_max_age_days"],
    )


# Gate 2: every volume accounted for


def test_a_mid_flight_or_degraded_volume_is_flagged():
    doc = {
        "items": [
            _volume("pvc-x", "attaching"),
            _volume("pvc-y", robustness="degraded"),
        ]
    }
    assert gates.unaccounted_volumes(lambda _path: doc) == [
        "volume pvc-y is degraded",
        "volume pvc-x is mid-flight (state=attaching)",
    ]


# Gate 3: the engine images


@pytest.mark.parametrize(
    ("engines", "says"),
    [
        pytest.param(
            [
                _engine("e:v1", refs=3),
                _engine("e:v2", state="deploying", refs=170),
            ],
            ["e:v2 (state=deploying)", "e:v1 (3 references)", "e:v2 (170 references)"],
            id="a-second-image-in-use",
        ),
        # The hop whose engines never moved: the new image is deployed and unused.
        pytest.param(
            [_engine("e:v1", refs=204), _engine("e:v2")],
            [
                "e:v1 (204 references) is in use, and Longhorn's default-engine-image is e:v2"
            ],
            id="the-old-image-in-use",
        ),
    ],
)
def test_engines_off_the_default_image_are_flagged(engines, says):
    images = [gates.EngineImage.from_item(item) for item in engines]
    assert gates.lagging_engine_images(images, "e:v2") == says


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero():
    code, out = _run()
    assert code == 0, out
    assert out.count(" ok — ") == 3


@pytest.mark.parametrize(
    ("number", "docs"),
    [
        (1, {"backups": []}),
        (2, {"volumes": {"items": [_volume("pvc-a", robustness="faulted")]}}),
        (3, {"engines": {"items": []}}),
        (3, {"default_engine": "longhornio/longhorn-engine:v1.13.0"}),
    ],
)
def test_the_exit_code_is_the_first_failing_gate(number, docs):
    code, out = _run(**docs)
    assert code == number, out
    assert f"gate {number} FAILED" in out
    assert f"gate {number + 1} " not in out


def test_a_failed_configmap_read_is_unavailable_not_a_fallback():
    out = io.StringIO()
    code = gates.run_gates(tools=failing_read(_tools(), "configmap"), now=NOW, out=out)
    assert code == gates.gate_runner.EX_UNAVAILABLE
    assert "gate 1" in out.getvalue() and "Forbidden" in out.getvalue()


def test_a_list_that_returns_nothing_is_unavailable_not_a_failed_gate():
    out = io.StringIO()
    code = gates.run_gates(
        tools=failing_read(_tools(), "backuptargets.longhorn.io"), now=NOW, out=out
    )
    assert code == gates.gate_runner.EX_UNAVAILABLE
    assert "returned no document" in out.getvalue()
