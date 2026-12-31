"""probe's REGISTRY names a `module=` for every `probe_lib` module that defines an entry point.

Checked against the literal names below, not against whatever `package_entry_points` returns.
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
        "usage",
        "vip_placement",
    }
)


def test_package_entry_points_matches_the_known_modules():
    assert package_entry_points(probe_lib) == sorted(EXPECTED_MODULES)


def test_the_list_shows_how_to_type_each_subcommand():
    lines = subcommands.list_lines()
    assert len(lines) == len(subcommands.SUBCOMMANDS)
    (cert,) = [line for line in lines if line.startswith("cert ")]
    assert cert == "cert [--sni SNI] target  # served TLS cert subject/dates"


def test_registry_completeness_guard_accepts_the_real_registry():
    subcommands.REGISTRY.assert_complete(EXPECTED_MODULES)  # must not raise
