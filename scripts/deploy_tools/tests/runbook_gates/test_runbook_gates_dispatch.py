"""`runbook_gates.py`, the one entry point over the six runbooks' gate modules.

Run: uv run pytest scripts/deploy_tools/tests/runbook_gates/test_runbook_gates_dispatch.py
"""

import importlib
import io
import subprocess

import pytest
from deploy_tools import runbook_gates
from deploy_tools.runbook_gates_lib import gate_runner

from lib.proc_testing import run
from lib.repo_paths import REPO

RUNBOOKS = frozenset(
    {
        "etcd-restore",
        "k3s-upgrade",
        "longhorn-dr",
        "longhorn-upgrade",
        "metallb-upgrade",
        "pinned-rotation",
    }
)


@pytest.mark.parametrize("argv", [[], ["no-such-runbook"], ["--gate", "3"]])
def test_a_missing_or_unknown_runbook_is_usage(argv, capsys):
    assert runbook_gates.main(argv) == gate_runner.EX_USAGE
    assert "etcd-restore" in capsys.readouterr().err


def test_the_rest_of_argv_reaches_the_runbook(monkeypatch, tmp_path):
    # `--gate 3` belongs to etcd-restore, so the dispatcher must hand it on untouched; had it been
    # dropped, gate 1 would exit 1 instead of 3.
    monkeypatch.setenv("ETCD_DRILL_STATE_DIR", str(tmp_path / "absent"))
    assert runbook_gates.main(["etcd-restore", "--gate", "3", "a/b.zip"]) == 3


@pytest.mark.parametrize("runbook", sorted(RUNBOOKS))
def test_each_runbook_answers_help_from_outside_the_repo(runbook, tmp_path):
    proc = run(
        [
            "uv",
            "run",
            "--project",
            str(REPO),
            "python",
            str(REPO / "scripts/deploy_tools/runbook_gates.py"),
            runbook,
            "--help",
        ],
        cwd=tmp_path,
        # A nested `uv run` resolves the dev group first, which a cold cache makes minutes.
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr
    command = f"runbook_gates.py {runbook}"
    # The gates of another runbook would clear an upgrade that cannot be undone.
    assert command in proc.stdout
    gates = importlib.import_module(f"{runbook_gates.LIB}.{runbook.replace('-', '_')}")
    assert f"scripts/deploy_tools/{command}" in (REPO / gates.RUNBOOK).read_text()


def test_a_cluster_that_answers_too_slowly_is_unread_not_a_failed_gate():
    def slow():
        raise subprocess.TimeoutExpired(["kubectl", "get", "nodes"], 60)

    out = io.StringIO()
    gates = [gate_runner.Gate(1, "nodes are Ready", slow)]
    assert (
        gate_runner.run_gates(gates, "a runbook", out=out) == gate_runner.EX_UNAVAILABLE
    )
    assert "cannot ask the cluster" in out.getvalue()
