"""`runbook_gates.py metallb-upgrade` against a fake kubectl: each gate's clean/flagged pair.

Both gates are the ones `k3s_upgrade.py` runs, so this file proves the wiring and the
numbering, not the verdicts themselves.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_metallb_upgrade.py
"""

import io

from _gates_fakes import fake_tools, raw
from deploy_tools.runbook_gates_lib import metallb_upgrade as gates
from lib import host_modules
from lib.repo_paths import REPO

import k3s_gates


def _node(name: str, ready: str = "True") -> dict:
    return {
        "metadata": {"name": name},
        "status": {"conditions": [{"type": "Ready", "status": ready}]},
    }


BOTH_READY = {"items": [_node("daniel-box"), _node("daniel-server")]}


def _run(read_hold=lambda: "none", nodes=BOTH_READY) -> tuple[int, str]:
    out = io.StringIO()
    tools = fake_tools({raw(k3s_gates.NODES_PATH): nodes})
    code = gates.run_gates(tools=tools, read_hold=read_hold, out=out)
    return code, out.getvalue()


def test_a_whole_cluster_with_no_hold_is_clean():
    code, out = _run()
    assert code == 0, out
    assert "all 2 gates passed" in out


def test_a_deploy_hold_is_flagged_as_gate_1():
    code, out = _run(lambda: "a" * 40 + " failed=sonarr")
    assert code == 1, out
    assert "a" * 40 in out


def test_a_missing_deploy_hold_is_flagged_as_gate_1():
    code, out = _run(lambda: None)
    assert code == 1, out


def test_a_notready_node_is_flagged_as_gate_2():
    code, out = _run(
        nodes={"items": [_node("daniel-box"), _node("daniel-server", "False")]},
    )
    assert code == 2, out
    assert "node daniel-server is Ready=False" in out


def test_the_runbook_a_stop_names_calls_the_script():
    runbook = (REPO / gates.RUNBOOK).read_text()
    assert "scripts/deploy_tools/runbook_gates.py metallb-upgrade" in runbook
