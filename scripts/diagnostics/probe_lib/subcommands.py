"""The list of probe.py's subcommands and the `REGISTRY` built from it: `--list` and dispatch.

Each subcommand is a `cli_parser.Subcommand` declared in the probe_lib module that backs it: its
name, its `--list` summary, its argparse help, a function that adds its arguments, its `run`
callable and its exit clause. The function sits beside the code that reads the namespace, so
each subcommand's arguments, however they differ (`ha` nests six subparsers), are described
where they are used. Adding a subcommand is its declaration in its own module plus one entry
in `SUBCOMMANDS`, whose order is the order `probe.py --help` lists them in.

`REGISTRY` carries each name, summary and `run`, and the module that defines `run`, which is
None for a subcommand that only streams a `curl` pipeline through `curl_pipeline.plan()`. A
subcommand with an exit clause is flagged "verdict". `probe.py`'s `main()` dispatches through
the registry, and `scripts/diagnostics/tests/probe_landing/test_probe_registry.py` checks that
every `probe_lib` module with an entry point is in it.

This module defines no `run_*` function of its own, so `lib.cli_registry.package_entry_points`
does not count it among the subcommand backends.
"""

from diagnostics.probe_lib import (
    alerts,
    arr,
    builder,
    claude_spend,
    curl_pipeline,
    flux,
    ha,
    health,
    host_unit,
    landing_blockers,
    landing_verdicts,
    longhorn,
    metrics,
    monitors,
    pi_plane,
    push_rules,
    qbit,
    queue_wait,
    readonly_rbac,
    stray_claims,
    usage,
    vip_placement,
)
from diagnostics.probe_lib.cli_parser import root_parser
from lib.cli_help import ArgumentParser
from lib.cli_registry import Registry

SUBCOMMANDS = (
    metrics.METRIC,
    pi_plane.TARGETS,
    curl_pipeline.LOKI_LABELS,
    metrics.LOKI_QUERY,
    alerts.ALERTS,
    longhorn.B2_LONGHORN,
    readonly_rbac.READONLY_RBAC,
    vip_placement.VIP_PLACEMENT,
    flux.FLUX,
    stray_claims.STRAY_CLAIMS,
    curl_pipeline.CERT,
    health.HEALTH,
    arr.ARR,
    qbit.QBIT,
    ha.HA,
    ha.HA_STATE,
    landing_blockers.LANDING,
    landing_verdicts.LANDING_VERDICTS,
    push_rules.PUSH_RULES,
    monitors.MONITORS,
    builder.BUILDER,
    host_unit.UNIT,
    usage.USAGE,
    claude_spend.CLAUDE_SPEND,
    queue_wait.QUEUE_WAIT,
)

REGISTRY = Registry("probe")
for _subcommand in SUBCOMMANDS:
    REGISTRY.add(
        _subcommand.name,
        _subcommand.run,
        _subcommand.summary,
        module=_subcommand.module,
        flags=("verdict",) if _subcommand.exits else (),
    )


def _parsers() -> tuple[ArgumentParser, dict[str, ArgumentParser]]:
    """probe.py's parser, and the subparser of each `SUBCOMMANDS` entry by name."""
    parser = root_parser()
    sub = parser.add_subparsers(dest="cmd")
    for subcommand in SUBCOMMANDS:
        subcommand.add_to(sub)
    return parser, sub.choices


def build_parser() -> ArgumentParser:
    """probe.py's parser: the top-level options, then one subparser per `SUBCOMMANDS` entry."""
    return _parsers()[0]


def list_lines() -> list[str]:
    """`--list`: how to type each subcommand, then what it answers, sorted by name."""
    _, parsers = _parsers()
    lines = []
    for subcommand in sorted(SUBCOMMANDS, key=lambda s: s.name):
        usage = " ".join(parsers[subcommand.name].format_usage().split())
        form = usage.removeprefix("usage: probe.py ").replace(" [-h]", "")
        lines.append(f"{form}  # {subcommand.summary}")
    return lines
