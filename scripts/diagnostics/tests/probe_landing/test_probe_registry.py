"""Every `probe_lib` module that defines an entry point backs a subcommand of probe.py."""

import importlib
import inspect
import pkgutil

import diagnostics.probe_lib as probe_lib
from diagnostics.probe_lib import subcommands

EXPECTED_MODULES = frozenset(
    {
        "alerts",
        "arr",
        "builder",
        "cert",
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
        "stray_claims",
        "usage",
        "vip_placement",
    }
)


def _modules_with_an_entry_point() -> set[str]:
    """The public modules of `probe_lib` that themselves define a `run_*` function."""
    found = set()
    for info in pkgutil.iter_modules(probe_lib.__path__):
        if info.name.startswith("_") or info.ispkg:
            continue
        module = importlib.import_module(f"{probe_lib.__name__}.{info.name}")
        if any(
            name.startswith("run_")
            and inspect.isfunction(obj)
            and obj.__module__ == module.__name__
            for name, obj in vars(module).items()
        ):
            found.add(info.name)
    return found


def test_every_module_with_an_entry_point_backs_a_subcommand():
    registered = {s.module for s in subcommands.SUBCOMMANDS}
    assert _modules_with_an_entry_point() == EXPECTED_MODULES
    assert registered == EXPECTED_MODULES


def test_the_list_shows_how_to_type_each_subcommand():
    lines = subcommands.list_lines()
    assert len(lines) == len(subcommands.SUBCOMMANDS)
    (cert,) = [line for line in lines if line.startswith("cert ")]
    assert cert == "cert [--sni SNI] target  # served TLS cert subject/dates"
