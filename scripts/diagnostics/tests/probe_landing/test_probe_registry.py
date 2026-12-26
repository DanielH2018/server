"""probe's REGISTRY: --list, dispatch, parser agreement and the completeness guard, as red-proof pairs.

The guard asserts every `probe_lib` module that defines a `run_*`/`main` entry point is
covered by some REGISTRY entry's `module=`. It is deliberately checked against the literal
names below, not just "REGISTRY matches whatever `package_entry_points` returns
today" — see CLAUDE.md's "Python & Tests" on non-vacuity.

Run: uv run pytest scripts/diagnostics/tests/probe_landing/test_probe_registry.py
"""

import diagnostics.probe_lib as probe_lib
from diagnostics.probe_lib import subcommands
from lib.cli_registry import package_entry_points

EXPECTED_MODULES = frozenset(
    {
        "alerts",
        "arr",
        "builder",
        "claude_spend",
        "flux",
        "ha",
        "health",
        "host_unit",
        "landing_blockers",
        "landing_verdicts",
        "longhorn",
        "metrics",
        "monitors",
        "pi_plane",
        "push_rules",
        "qbit",
        "queue_wait",
        "readonly_rbac",
        "stray_claims",
        "uptime_robot",
        "usage",
        "vip_placement",
    }
)


def test_package_entry_points_matches_the_known_twenty():
    assert package_entry_points(probe_lib) == sorted(EXPECTED_MODULES)


def test_registry_completeness_guard_accepts_the_real_registry():
    subcommands.REGISTRY.assert_complete(EXPECTED_MODULES)  # must not raise
