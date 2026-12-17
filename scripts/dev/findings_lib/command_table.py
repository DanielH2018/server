"""The list of findings.py's subcommands, and the parser built from it.

Each subcommand is a `cli.Subcommand` declared beside its handler, in the `findings_lib`
module that holds the handler. `SUBCOMMANDS` is the one table: `build_parser` adds a parser
for each entry, `findings.py`'s `main` calls the entry whose name was parsed, and the docs'
subcommand table reads it. Its order is the order `findings.py --help` lists them in. Adding a
subcommand is its declaration in its module plus one entry here.

The table lives here rather than in `cli.py` because every command module imports `cli.py`.
"""

from dev.findings_lib import (
    claim_cli,
    export_cli,
    history_cli,
    milestone_cli,
    new_issue_probe,
    next_cli,
    register_cli,
    report_cli,
    withhold_cli,
)
from dev.findings_lib.cli import Subcommand, root_parser
from lib.cli_help import ArgumentParser

SUBCOMMANDS: tuple[Subcommand, ...] = (
    report_cli.OPEN,
    withhold_cli.DEFER,
    withhold_cli.BLOCK,
    withhold_cli.ASSIST,
    withhold_cli.RESERVE,
    report_cli.REMEDY,
    report_cli.TOUCH,
    report_cli.COMMENT,
    claim_cli.CLAIM,
    claim_cli.RELEASE,
    claim_cli.CLAIMS,
    claim_cli.REAP,
    milestone_cli.MILESTONE,
    report_cli.CLOSE,
    register_cli.LIST,
    history_cli.HISTORY,
    history_cli.SHOW,
    export_cli.EXPORT,
    register_cli.SYNC_LABELS,
    register_cli.SYNC_BOARD,
    register_cli.VERIFY,
    next_cli.NEXT,
    new_issue_probe.NEW_ISSUES,
)

BY_NAME: dict[str, Subcommand] = {s.name: s for s in SUBCOMMANDS}


def build_parser(description: str) -> ArgumentParser:
    """findings.py's parser, with one subparser per `SUBCOMMANDS` entry.

    Args:
        description: the top-level ``--help`` banner, which `findings.py`'s docstring owns.
    """
    parser, sub = root_parser(description)
    for subcommand in SUBCOMMANDS:
        subcommand.add_to(sub)
    return parser
