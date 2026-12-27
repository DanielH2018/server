"""`runbook_gates.py longhorn-upgrade` against a fake kubectl: each gate's clean/flagged pair, the stop
order, and the exit code naming the gate.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_longhorn_upgrade.py
"""

import io

import pytest
from _gates_fakes import BOTH_ARMED, failing_read, fake_tools, raw, target
from deploy_tools.runbook_gates_lib import longhorn_upgrade as gates
from lib import yaml_fast
from lib.json_types import as_object
from lib.longhorn_lib.longhorn_objects import BackupTarget

import k3s_gates

NOW = 1_800_000_000.0
DAY = 86400.0


def _volume(name: str, state: str = "attached", robustness: str = "healthy") -> dict:
    return {
        "metadata": {"name": name},
        "status": {"state": state, "robustness": robustness},
    }


def _engine(image: str, state: str = "deployed", refs: int = 0) -> dict:
    return {
        "metadata": {"name": image.rsplit(":", 1)[-1]},
        "spec": {"image": image},
        "status": {"state": state, "refCount": refs},
    }


SETTLED_VOLUMES = {"items": [_volume("pvc-a"), _volume("pvc-b", "detached", "unknown")]}
ONE_ENGINE = {"items": [_engine("longhornio/longhorn-engine:v1.12.1", refs=176)]}

CM_ARGS = ("-n", "homelab", *gates.drill_stamps.CONFIGMAP_GET_ARGS)


def _stamps(data: dict) -> dict:
    """The drill's stamp ConfigMap as `kubectl get -o json` prints it."""
    return {
        "kind": "ConfigMap",
        "metadata": {"name": gates.drill_stamps.CONFIGMAP},
        "data": data,
    }


FRESH = {"last-success": f"{int(NOW - DAY)}"}


def _targets(doc: dict) -> list[BackupTarget]:
    return [BackupTarget.from_item(item) for item in doc["items"]]


def _engines(doc: dict) -> list[gates.EngineImage]:
    return [gates.EngineImage.from_item(item) for item in doc["items"]]


def _stale(configmap: dict | None) -> list[str]:
    stamps = gates.drill_stamps.from_configmap(configmap, "homelab")
    return gates.stale_restore_drill(stamps, 3 * DAY, NOW)


def _run(
    targets=BOTH_ARMED,
    volumes=SETTLED_VOLUMES,
    engines=ONE_ENGINE,
    now=NOW,
    stamps=None,
):
    """`stamps` is the stamp ConfigMap's data, a drill that passed a day ago by default."""
    tools = fake_tools(
        {
            CM_ARGS: _stamps(FRESH if stamps is None else stamps),
            gates.TARGETS_ARGS: targets,
            raw(k3s_gates.VOLUMES_PATH): volumes,
            gates.ENGINE_IMAGES_ARGS: engines,
        }
    )
    out = io.StringIO()
    code = gates.run_gates(tools=tools, max_age_s=3 * DAY, now=now, out=out)
    return code, out.getvalue()


# Gate 1: the backup target


def test_a_disarmed_default_or_an_unavailable_armed_target_is_flagged():
    doc = {
        "items": [
            target("default", "", False),
            target("r2", "s3://bucket@auto/longhorn", False),
        ]
    }
    assert gates.unreachable_targets(_targets(doc), gates.REQUIRED_TARGETS) == [
        "default (disarmed: backupTargetURL is empty)",
        "r2 (armed, available=False)",
    ]


def test_a_disarmed_target_the_runbook_does_not_need_is_clean():
    doc = {
        "items": [
            target("default", "s3://bucket@us-east-005/longhorn", True),
            target("r2", "", False),
        ]
    }
    assert gates.unreachable_targets(_targets(doc), gates.REQUIRED_TARGETS) == []


# Gate 2: the restore drill


def test_an_absent_or_stampless_configmap_is_a_drill_that_never_passed():
    """No host directory stands in for the ConfigMap any more; neither reads as a pass."""
    for doc in (None, _stamps({"candidates": "pvc-a\n"})):
        found = _stale(doc)
        assert len(found) == 1 and "has ever passed" in found[0], found


def test_the_window_is_the_k3s_roles_own_number():
    # One source for the threshold: the same default monitor-bridge's check 7 is rendered from.
    defaults: dict = as_object(
        yaml_fast.safe_load(gates.K3S_HOST_CHECKS_DEFAULTS.read_text()),
        "k3s host checks defaults",
    )
    assert gates.restore_drill_max_age_s() == defaults[gates.MAX_AGE_KEY] * DAY > 0


# Gate 3: every volume accounted for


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


# Gate 4: the engine images


def test_a_second_referenced_image_or_an_undeployed_one_is_flagged():
    doc = {
        "items": [
            _engine("longhornio/longhorn-engine:v1.11.3", refs=3),
            _engine("longhornio/longhorn-engine:v1.12.1", state="deploying", refs=170),
        ]
    }
    assert gates.lagging_engine_images(_engines(doc)) == [
        "longhornio/longhorn-engine:v1.12.1 (state=deploying)",
        "longhornio/longhorn-engine:v1.11.3 (3 references)",
        "longhornio/longhorn-engine:v1.12.1 (170 references)",
    ]


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero():
    code, out = _run()
    assert code == 0, out
    assert out.count(" ok — ") == 4


@pytest.mark.parametrize(
    ("number", "docs"),
    [
        (1, {"targets": {"items": [target("default", "", False)]}}),
        (3, {"volumes": {"items": [_volume("pvc-bad", robustness="faulted")]}}),
        (3, {"volumes": {"items": []}}),
        (4, {"engines": {"items": []}}),
        (
            4,
            {
                "engines": {
                    "items": [
                        _engine("e:v1", refs=1),
                        _engine("e:v2", refs=1),
                    ]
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


def test_a_stale_drill_stops_at_gate_two_before_the_volume_read():
    code, out = _run(now=NOW + 10 * DAY)
    assert code == 2
    assert "gate 3" not in out


def test_a_failed_configmap_read_is_unavailable_not_a_fallback():
    tools = failing_read(fake_tools({gates.TARGETS_ARGS: BOTH_ARMED}), "configmap")
    out = io.StringIO()
    code = gates.run_gates(tools=tools, out=out)
    assert code == gates.gate_runner.EX_UNAVAILABLE
    assert "gate 2" in out.getvalue() and "Forbidden" in out.getvalue()


def test_a_list_that_returns_nothing_is_unavailable_not_a_failed_gate():
    tools = failing_read(
        fake_tools({gates.TARGETS_ARGS: BOTH_ARMED}), "backuptargets.longhorn.io"
    )
    out = io.StringIO()
    code = gates.run_gates(tools=tools, out=out)
    assert code == gates.gate_runner.EX_UNAVAILABLE
    assert "returned no document" in out.getvalue()
