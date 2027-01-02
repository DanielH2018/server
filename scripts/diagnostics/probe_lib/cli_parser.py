"""probe.py's top-level parser, the `Subcommand` each probe_lib module declares, and help helpers.

A subcommand's parser lives in the probe_lib module that backs it, as a `Subcommand` holding its
name, `--list` summary, argparse help, arguments, callable and exit clause.
`subcommands.py:build_parser` takes `root_parser()` and adds one subparser per declaration, so
this file names no subcommand. A census row of
`tests/repo/census_rows/test_census_rows_python.py` refuses an `add_parser("<name>"` here.

Every module that declares a subcommand imports this one, and the landing process imports
`builder.py` and `landing_verdicts.py`, so this module imports nothing from `probe_lib`.
"""

import argparse
import dataclasses
from collections.abc import Callable

from lib.cli_help import ArgumentParser, VerdictHelp
from lib.exit_codes import PROBE_FAILED, PROBE_OK, PROBE_UNREADABLE, contract

# The key of probe.py's row in `CONTRACTS`.
ENTRY_POINT = "scripts/diagnostics/probe.py"
# DECIDED: probe.py prints the shape of `land.sh`'s `VERDICT:` line under its OWN prefix, because
# its lines can sit above a landing's verdict in one logfile, where `grep -m1 '^VERDICT:'` takes
# the first match.
VERDICT_PREFIX = "PROBE-VERDICT"
DRY_RUN_HELP = "print the command(s) instead of running"


def verdict_line(path: str, rc: int) -> str | None:
    """The last line of the subcommand `path` that exits `rc`, or None when `rc` is no verdict."""
    for code in contract(ENTRY_POINT):
        if code.value == rc and code.verdict:
            return f"{VERDICT_PREFIX}: {code.verdict} (probe.py {path}, exit {rc})"
    return None


def exits(ok: str, fail: str) -> str:
    """The exit clause every verdict subcommand's help carries, so all of them read alike.

    Args:
        ok: what exit 0 means for this subcommand.
        fail: what exit 1 means for it.
    """
    return (
        f"exit {PROBE_OK} = {ok}, {PROBE_FAILED} = {fail}, "
        f"{PROBE_UNREADABLE} = the probe could not read its source"
    )


def verdict_help(summary: str, ok: str, fail: str) -> VerdictHelp:
    """`add_parser` keywords that end a verdict subcommand's `help` and `--help` with `exits`."""
    text = f"{summary} ({exits(ok, fail)})"
    return {"help": text, "description": text}


def flag(parser: argparse.ArgumentParser, name: str, help: str) -> None:
    """Add a `store_true` option, the shape most of the subcommands' switches take."""
    parser.add_argument(name, action="store_true", help=help)


@dataclasses.dataclass(frozen=True)
class Subcommand:
    """One probe.py subcommand, declared in the probe_lib module that backs it.

    Attributes:
        name: the word after `probe.py`.
        summary: its `probe.py --list` line.
        help: its line in `probe.py --help`. With `exits` set, its own `--help` prints it too.
        arguments: adds its arguments to the subparser `_build_parser` makes for it.
        run: what probe.py calls for it, with the parsed namespace; it returns the exit code.
        exits: what exit 0 and exit 1 mean, for a subcommand whose output ends with a
            `PROBE-VERDICT:` line. `ha` judges only some of its nested subcommands, so it
            leaves this unset and its module names them in `VERDICT_HA_SUBCOMMANDS`.
        aliases: other names it answers to. `ns.cmd` holds `name` whichever was typed.
        dry_run: whether `run` reads `ns.dry_run`. `--dry-run` is a usage error without it.
    """

    name: str
    summary: str
    help: str
    run: Callable[..., int]
    arguments: Callable[[ArgumentParser], None] | None = None
    exits: tuple[str, str] | None = None
    aliases: tuple[str, ...] = ()
    dry_run: bool = True

    @property
    def module(self) -> str:
        """The probe_lib module that defines `run`."""
        return self.run.__module__.rpartition(".")[2]

    def add_to(self, sub: argparse._SubParsersAction[ArgumentParser]) -> None:
        """Add this subcommand's parser to probe.py's subparsers."""
        if self.exits:
            parser = sub.add_parser(
                self.name,
                aliases=self.aliases,
                **verdict_help(self.help, *self.exits),
            )
        else:
            parser = sub.add_parser(self.name, aliases=self.aliases, help=self.help)
        parser.set_defaults(cmd=self.name)
        if self.dry_run:
            # SUPPRESS, so a subparser that lacks the flag keeps the top-level value.
            parser.add_argument(
                "--dry-run",
                action="store_true",
                default=argparse.SUPPRESS,
                help=DRY_RUN_HELP,
            )
        if self.arguments:
            self.arguments(parser)


def _epilog() -> str:
    """Every code in probe.py's exit contract, rendered from `CONTRACTS` rather than restated."""
    codes = "; ".join(
        f"{c.value} = {c.meaning.rstrip('.')}" for c in contract(ENTRY_POINT)
    )
    return (
        f"Exit codes of every verdict subcommand: {codes}. A verdict subcommand's last line "
        "is `PROBE-VERDICT: <ok|fail|skip|unreadable> (<detail>)`, except under --json or "
        "--dry-run."
    )


def root_parser() -> ArgumentParser:
    """probe.py's parser with its top-level options and no subcommand yet."""
    p = ArgumentParser(
        prog="probe.py", description="read-only homelab diagnostics", epilog=_epilog()
    )
    flag(p, "--dry-run", DRY_RUN_HELP)
    flag(
        p,
        "--list",
        "list every subcommand with its description and exit; it needs no subcommand",
    )
    return p
