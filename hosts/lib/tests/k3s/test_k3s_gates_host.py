"""The checks each mode of `k3s_gates` runs."""

import k3s_gates
import pytest
from _k3s_gates_fixtures import NOW, VERSION, fake_get, healthy

STORAGE = {"volumes", "backups", "nodes", "coredns"}


@pytest.mark.parametrize(
    "mode, more",
    [
        ("server", {"server restart"}),
        ("agent", {"server plan", "server restart"}),
        ("host", {"suc idle", "flux settled"}),
    ],
)
def test_each_mode_runs_its_checks_and_passes_a_healthy_cluster(mode, more):
    checks = k3s_gates.checks_for(mode, fake_get(healthy()), VERSION, lambda: NOW, [])
    assert {name for name, _ in checks} == STORAGE | more
    assert k3s_gates.run_round(checks) == []
