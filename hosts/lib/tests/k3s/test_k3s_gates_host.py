"""The three modes of `k3s_gates`, and the restart marker each reads under `--host-root`."""

import k3s_gates
import pytest
from _k3s_gates_fixtures import NOW, VERSION, fake_get, healthy


def _round(mode, root, guard=False):
    checks = k3s_gates.checks_for(
        mode, fake_get(healthy()), str(root), VERSION, lambda: NOW, guard, []
    )
    return k3s_gates.run_round(checks)


@pytest.mark.parametrize("mode", ["server", "agent"])
def test_the_marker_refuses_both_prepare_modes_and_its_absence_passes(mode, tmp_path):
    assert _round(mode, tmp_path) == []
    (tmp_path / "run/homelab-k3s-restart").mkdir(parents=True)
    found = _round(mode, tmp_path)
    assert [f for f in found if f.startswith("restart marker:")]


def test_host_mode_passes_with_the_marker_present(tmp_path):
    (tmp_path / "run/homelab-k3s-restart").mkdir(parents=True)
    assert _round("host", tmp_path, guard=True) == []


def _names(mode, guard=False):
    checks = k3s_gates.checks_for(
        mode, fake_get(healthy()), "/", VERSION, lambda: NOW, guard, []
    )
    return {name for name, _ in checks}


def test_each_mode_runs_the_checks_the_plan_names():
    storage = {"volumes", "backups", "nodes", "coredns"}
    assert _names("server") == storage | {"restart marker", "server restart"}
    assert _names("agent") == storage | {
        "server plan",
        "restart marker",
        "server restart",
    }
    assert _names("host") == storage | {"suc idle", "flux settled"}
    assert _names("host", guard=True) == _names("host") | {"server restart"}
