"""The shard packer charges the render prebuilds a shard triggers, not only its test seconds.

`prebuild_seconds` is the oracle: whatever prebuild a shard's membership costs, `assign` must
pack against it, so the projected legs finish together.

Run: uv run pytest scripts/dev/tests/ci/test_pytest_shard_prebuild.py
"""

from dev import pytest_shard
from dev import shard_prebuild

# CI's matrix in `.github/workflows/ci.yml`.
CI_SHARDS = 6
RESOLVABLE_SPREAD_SECONDS = 4.0


def _projected(members: list[str], weights: dict[str, float]) -> float:
    tests = sum(weights[f] + pytest_shard._PER_FILE_SECONDS for f in members)
    return tests + shard_prebuild.prebuild_seconds(members)


def test_the_ci_split_balances_test_seconds_and_prebuilds_together():
    """The Verify-by's leg gap, projected: the legs holding the census files carried 64 runner
    seconds more prebuild than the split projected, which is the 14-17s gap CI measured."""
    files = pytest_shard.census()
    weights = dict.fromkeys(files, 1.0)
    loads = [
        _projected(pytest_shard.shard_files(i, CI_SHARDS, files, weights), weights)
        for i in range(1, CI_SHARDS + 1)
    ]
    assert max(loads) - min(loads) < RESOLVABLE_SPREAD_SECONDS, loads


def test_the_tree_s_indirect_k8s_render_readers_are_charged_the_render():
    """Non-vacuity over the real tree: one module per path that loads `_k8s_render` without
    naming it, as a collection with an import trace on `_k8s_render` showed."""
    for indirect in (
        "tests/k8s/rendered_properties/test_container_port_name_property.py",
        "tests/deploy/test_k8s_autodeploy_guard.py",
        "k8s/roles/monitor-bridge/tests/check_bodies/test_b2_storage.py",
    ):
        assert "k8s" in shard_prebuild.prebuild_kinds(indirect), indirect
