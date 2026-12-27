"""`runbook_gates.py pinned-rotation` against a fake kubectl, a registry in `tmp_path` and a patched
environment: each gate's clean/flagged pair, the stop order, and the exit code naming the gate.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_pinned_rotation.py
"""

import io
from datetime import UTC, date, datetime

import pytest
from _gates_fakes import fake_tools
from deploy_tools.runbook_gates_lib import pinned_rotation as gates
from lib.longhorn_lib.longhorn_objects import LonghornSnapshot, LonghornVolume
from secrets_mgmt.rotation_tools import load_registry
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry

NOW = 1_800_000_000.0
HOUR = 3600.0
VOLUME = "pvc-4ee9f2af-9a09-4011-994f-57395434ae28"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _volume(name: str, namespace: str, pvc: str) -> dict:
    return {
        "metadata": {"name": name},
        "status": {"kubernetesStatus": {"namespace": namespace, "pvcName": pvc}},
    }


def _snapshot(volume: str, epoch: float, ready=True, recurring: str | None = None):
    labels = {"RecurringJob": recurring} if recurring else {}
    return {
        "metadata": {"name": f"snap-{int(epoch)}"},
        "spec": {"volume": volume},
        "status": {"readyToUse": ready, "creationTime": _iso(epoch), "labels": labels},
    }


def _deployment(available: int) -> dict:
    return {
        "metadata": {"name": "authelia"},
        "status": {"availableReplicas": available},
    }


VOLUMES = {"items": [_volume(VOLUME, "homelab", "authelia-config")]}
FRESH = {"items": [_snapshot(VOLUME, NOW - HOUR)]}


def _no_fresh_snapshot(volumes: dict, snapshots: dict) -> list[str]:
    return gates.no_fresh_snapshot(
        [LonghornVolume.from_item(item) for item in volumes["items"]],
        [LonghornSnapshot.from_item(item) for item in snapshots["items"]],
        NOW,
    )


def _registry_yaml(tier: str) -> str:
    return f"entries:\n  {gates.SECRET}:\n    last_rotated: '2025-06-27'\n    tier: {tier}\n"


@pytest.fixture
def plain_shell(tmp_path):
    """The server kubeconfig a plain shell on daniel-box sees; the environ is passed empty."""
    kubeconfig = tmp_path / "k3s.yaml"
    kubeconfig.write_text("")
    return kubeconfig


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "secret_rotation.yml"
    path.write_text(_registry_yaml("pinned"))
    return path


def _run(registry, kubeconfig, snapshots=FRESH, available=1, environ=None):
    tools = fake_tools(
        {
            gates.VOLUMES_ARGS: VOLUMES,
            gates.SNAPSHOTS_ARGS: snapshots,
            gates.DEPLOYMENT_ARGS: _deployment(available),
        }
    )
    out = io.StringIO()
    code = gates.run_gates(
        tools=tools,
        registry=registry,
        environ={} if environ is None else environ,
        server_kubeconfig=kubeconfig,
        now=NOW,
        out=out,
    )
    return code, out.getvalue()


# Gate 1: the registry row


def test_the_real_registry_still_pins_the_secret():
    assert gates.not_pinned(load_registry(gates.REGISTRY)) == []


def test_another_tier_a_record_key_or_a_missing_row_is_flagged():
    recorded = (
        f"{gates.SECRET} is a `source: record` key — the app holds the credential"
    )
    row = Entry("auto", date(2025, 6, 27), "record")
    assert gates.not_pinned(Registry({gates.SECRET: row})) == [
        f"{gates.SECRET} is tier auto, not pinned",
        recorded,
    ]
    pinned = Entry("pinned", date(2025, 6, 27), "record")
    assert gates.not_pinned(Registry({gates.SECRET: pinned})) == [recorded]
    assert "not in the registry" in gates.not_pinned(Registry())[0]


# Gate 2: the snapshot


def test_a_recurring_stale_or_unready_snapshot_does_not_count():
    doc = {
        "items": [
            _snapshot(VOLUME, NOW - 600, recurring="daily-backup"),
            _snapshot(VOLUME, NOW - 300, ready=False),
            _snapshot("pvc-other", NOW - 60),
        ]
    }
    found = _no_fresh_snapshot(VOLUMES, doc)
    assert len(found) == 1 and "take one in the Longhorn UI first" in found[0]
    stale = {"items": [_snapshot(VOLUME, NOW - 3 * HOUR)]}
    assert _no_fresh_snapshot(VOLUMES, stale) == [
        "the newest hand-taken snapshot of authelia-config is 3.0 h old (window 2 h) — "
        "take a fresh one"
    ]


# Gate 4: the shell


def test_a_claude_session_or_another_host_is_flagged(plain_shell, tmp_path):
    found = gates.wrong_shell({gates.CLAUDE_SESSION_VAR: "1"}, tmp_path / "absent.yaml")
    assert len(found) == 2
    assert "run the commands on daniel-box" in found[0]
    assert "transcribed" in found[1]


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero(registry, plain_shell):
    code, out = _run(registry, plain_shell)
    assert code == 0, out
    assert out.count(" ok — ") == 4


def test_an_auto_tier_row_stops_at_gate_one_before_any_cluster_read(
    registry, plain_shell
):
    registry.write_text(_registry_yaml("auto"))
    code, out = _run(registry, plain_shell)
    assert code == 1
    assert "gate 2" not in out


@pytest.mark.parametrize(
    ("number", "kwargs"),
    [
        (2, {"snapshots": {"items": []}}),
        (3, {"available": 0}),
    ],
)
def test_the_exit_code_is_the_first_failing_gate(registry, plain_shell, number, kwargs):
    code, out = _run(registry, plain_shell, **kwargs)
    assert code == number
    assert f"gate {number} FAILED" in out
    assert f"gate {number + 1} " not in out


def test_a_claude_session_is_the_last_gate_to_refuse(registry, plain_shell):
    # The three state gates still report from a Claude session; only the all-clear is withheld.
    code, out = _run(registry, plain_shell, environ={gates.CLAUDE_SESSION_VAR: "1"})
    assert code == 4
    assert out.count(" ok — ") == 3
