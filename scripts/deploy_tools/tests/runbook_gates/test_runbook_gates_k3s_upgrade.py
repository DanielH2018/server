"""`runbook_gates.py k3s-upgrade` against a fake kubectl: each gate's clean/flagged pair, the stop order,
and the exit code naming the gate.

The runner takes a `lib.kubectl.Tools`, so the cluster reads are answered from canned JSON
keyed on the kubectl arguments and nothing touches a live API server. `DEPLOY_HOLD` is
answered by a function the test hands the runner. The volume, backup and node rules are
`k3s_gates`'s, and `hosts/lib/tests/k3s/test_k3s_gates_checks.py` holds each one's cases.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_k3s_upgrade.py
"""

import io
import subprocess

import pytest
from _gates_fakes import NODES_ARGS, fake_tools, raw
from deploy_tools.runbook_gates_lib import k3s_upgrade as gates
from deploy_tools.runbook_gates_lib.gate_runner import EX_UNAVAILABLE
from lib import kubectl
from deploy_tools.land_lib.pin_reads import Unreadable as HoldUnreadable
from lib.proc_testing import run

from lib.repo_paths import REPO as _REPO

import k3s_gates

_RUNBOOK = _REPO / "docs" / "recovery/upgrades/k3s-upgrade.md"


def _volume(name: str, robustness: str, state: str = "attached") -> dict:
    return {
        "metadata": {"name": name},
        "status": {"state": state, "robustness": robustness},
    }


def _backup(name: str, state: str) -> dict:
    return {"metadata": {"name": name}, "status": {"state": state}}


def _node(name: str, ready: str = "True") -> dict:
    return {
        "metadata": {"name": name},
        "status": {"conditions": [{"type": "Ready", "status": ready}]},
    }


HEALTHY_VOLUMES = {
    "items": [_volume("pvc-a", "healthy"), _volume("pvc-b", "unknown", "detached")]
}
SETTLED_BACKUPS = {
    "items": [_backup("backup-1", "Completed"), _backup("backup-2", "Error")]
}
BOTH_READY = {"items": [_node("daniel-box"), _node("daniel-server")]}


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


def test_a_deploy_hold_that_reads_none_is_clean():
    assert gates.deploy_hold(_no_hold) == []


@pytest.mark.parametrize("value", [None, "", "abc1234 failed=sonarr"])
def test_any_other_deploy_hold_is_flagged(value):
    """A missing or empty variable reads as an error, never as no hold."""
    assert len(gates.deploy_hold(lambda: value)) == 1


# The runner: order, stop, exit code


def test_all_gates_passing_exits_zero():
    code, out = _run()
    assert code == 0
    assert out.count(" ok — ") == 4, out


@pytest.mark.parametrize(
    ("number", "docs"),
    [
        (1, {"volumes": {"items": [_volume("pvc-bad", "degraded")]}}),
        (1, {"volumes": {"items": []}}),
        (2, {"backups": {"items": [_backup("b1", "Pending")]}}),
        (
            4,
            {
                "nodes": {
                    "items": [_node("daniel-box"), _node("daniel-server", "False")]
                }
            },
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


def test_a_list_that_returns_nothing_is_unavailable_not_a_failed_gate():
    tools = _tools()
    real_run = tools.run

    def run(argv, timeout):
        if k3s_gates.VOLUMES_PATH in argv:
            return subprocess.CompletedProcess(argv, 1, "", "Forbidden")
        return real_run(argv, timeout)

    out = io.StringIO()
    code = gates.run_gates(
        tools=kubectl.Tools(run, tools.find_tool, tools.find_kubeconfig),
        read_hold=_no_hold,
        out=out,
    )
    assert code == EX_UNAVAILABLE
    assert "returned no document" in out.getvalue()


@pytest.mark.parametrize("doc", [{}, {"items": None}, {"items": ["pvc-a"]}])
def test_a_document_that_is_no_list_of_objects_is_unavailable(doc):
    code, out = _run(volumes=doc)
    assert code == EX_UNAVAILABLE
    assert "gate 1 (no degraded Longhorn volume): cannot decide" in out


def test_the_wrong_cluster_is_refused_not_graded():
    stage = {"items": [_node("daniel-stage")]}
    out = io.StringIO()
    code = gates.run_gates(
        tools=fake_tools({NODES_ARGS: stage}), read_hold=_no_hold, out=out
    )
    assert code == EX_UNAVAILABLE
    assert "cannot ask the cluster" in out.getvalue()


def test_the_exit_codes_are_the_gate_positions():
    # The runbook cites "gate 1" by number; a reorder would silently renumber the exit codes.
    assert [g.number for g in gates.GATES] == [1, 2, 3, 4]
    assert gates.GATES[2].check is gates._gate_hold


def test_the_runbook_calls_the_script_and_it_runs():
    """`docs/recovery/upgrades/k3s-upgrade.md` must name this entry point, and the entry point must import.

    `test_documented_paths_exist.py` only sees a `file:line` citation, so a bare path in the
    runbook is invisible to it. Running the script with a bad flag exercises its imports
    from the installed root, with nothing of pytest's `pythonpath`, which the in-process
    import above cannot.
    """
    script = "scripts/deploy_tools/runbook_gates.py"
    assert f"{script} k3s-upgrade" in _RUNBOOK.read_text()
    proc = run(
        ["uv", "run", "python", str(_REPO / script), "k3s-upgrade", "--bogus"],
        cwd=_REPO,
        # A cold `uv` cache resolves the whole dev group before the script runs.
        timeout=300,
    )
    assert proc.returncode == 64, proc.stderr
