"""`runbook_gates.py k3s-upgrade` against a fake kubectl: each gate's clean/flagged pair, the stop order,
and the exit code naming the gate.

The runner takes a `lib.kubectl.Tools`, so the cluster reads are answered from canned JSON
keyed on the kubectl arguments and nothing touches a live API server. `DEPLOY_HOLD` is
answered by a function the test hands the runner. The volume, backup and node rules are
`k3s_gates`'s, and `hosts/lib/tests/k3s/test_k3s_gates_checks.py` holds each one's cases.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_k3s_upgrade.py
"""

import io

import pytest
from _gates_fakes import BOTH_READY, NODES_ARGS, fake_tools, node, raw
from deploy_tools.runbook_gates_lib import k3s_upgrade as gates
from deploy_tools.runbook_gates_lib.gate_runner import EX_UNAVAILABLE
from lib import kubectl
from deploy_tools.land_lib.pin_reads import Unreadable as HoldUnreadable

import k3s_gates


def _volume(name: str, robustness: str, state: str = "attached") -> dict:
    return {
        "metadata": {"name": name},
        "status": {"state": state, "robustness": robustness},
    }


def _backup(name: str, state: str) -> dict:
    return {"metadata": {"name": name}, "status": {"state": state}}


HEALTHY_VOLUMES = {
    "items": [_volume("pvc-a", "healthy"), _volume("pvc-b", "unknown", "detached")]
}
SETTLED_BACKUPS = {
    "items": [_backup("backup-1", "Completed"), _backup("backup-2", "Error")]
}


def _tools(
    volumes=HEALTHY_VOLUMES, backups=SETTLED_BACKUPS, nodes=BOTH_READY
) -> kubectl.Tools:
    """A `Tools` whose kubectl answers the three reads from the given documents."""
    return fake_tools(
        {
            raw(k3s_gates.VOLUMES_PATH): volumes,
            raw(k3s_gates.BACKUPS_PATH): backups,
            raw(k3s_gates.NODES_PATH): nodes,
        }
    )


def _no_hold() -> str:
    return "none"


def _run(read_hold=_no_hold, **docs) -> tuple[int, str]:
    out = io.StringIO()
    code = gates.run_gates(tools=_tools(**docs), read_hold=read_hold, out=out)
    return code, out.getvalue()


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero():
    code, out = _run()
    assert code == 0
    assert out.count(" ok — ") == 4, out


@pytest.mark.parametrize(
    ("number", "docs"),
    [
        (1, {"volumes": {"items": [_volume("pvc-bad", "degraded")]}}),
        (2, {"backups": {"items": [_backup("b1", "Pending")]}}),
        (
            4,
            {"nodes": {"items": [node("daniel-box"), node("daniel-server", "False")]}},
        ),
    ],
)
def test_the_exit_code_is_the_first_failing_gate(number, docs):
    code, out = _run(**docs)
    assert code == number
    assert f"gate {number} FAILED" in out
    # Nothing after the failing gate ran.
    assert f"gate {number + 1} " not in out


def test_a_deploy_hold_stops_at_gate_three_before_the_node_read():
    code, out = _run(lambda: "deadbeef failed=sonarr")
    assert code == 3
    assert "deadbeef" in out
    assert "gate 4" not in out


def test_an_unreadable_deploy_hold_is_unavailable_not_gate_three():
    """A placeholder offender would exit with the hold gate's number, claiming a hold."""

    def unreadable() -> str:
        raise HoldUnreadable("DEPLOY_HOLD: connection refused")

    code, out = _run(unreadable)
    assert code == EX_UNAVAILABLE
    assert "cannot ask the cluster" not in out
    assert "DEPLOY_HOLD: connection refused" in out


@pytest.mark.parametrize("doc", [{}, {"items": None}, {"items": ["pvc-a"]}])
def test_a_document_that_is_no_list_of_objects_is_unavailable(doc):
    code, out = _run(volumes=doc)
    assert code == EX_UNAVAILABLE
    assert "gate 1 (no degraded Longhorn volume): cannot decide" in out


def test_the_wrong_cluster_is_refused_not_graded():
    stage = {"items": [node("daniel-stage")]}
    out = io.StringIO()
    code = gates.run_gates(
        tools=fake_tools({NODES_ARGS: stage}), read_hold=_no_hold, out=out
    )
    assert code == EX_UNAVAILABLE
    assert "cannot ask the cluster" in out.getvalue()
