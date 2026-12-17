"""What every `findings.py` subcommand declaration shares: its shape and its common arguments.

Each subcommand is a `Subcommand` declared beside its handler, in the `findings_lib/*_cli.py`
module that holds the handler. `findings_lib/command_table.py` lists the declarations and builds
the parser from them, so a subcommand's name, help and arguments are written once. This module
holds what the command modules import: the `Subcommand` shape, the root parser, the `--dry-run`,
`--repo` and `--milestone` arguments, the `worktree_name` type of every `--worktree`, and
`example_command`. It imports no command module, so every command module can import it.
"""

import argparse
import dataclasses
from collections.abc import Callable
from typing import NewType

from dev.findings_lib.boundaries import FindingsTools
from lib.cli_help import ArgumentParser

WorktreeName = NewType("WorktreeName", str)


def worktree_name(text: str) -> WorktreeName:
    """``text`` as a branch a claim trailer can carry; the `type=` of every `--worktree`.

    `Claim: `<name>`` captures `[^`\\n]+` between backticks, so a name holding a backtick
    or a line break would post a claim comment that then fails to parse on read-back, and
    `claim` would report losing a race to nobody.

    Raises:
        argparse.ArgumentTypeError: the name is empty, has leading or trailing whitespace,
            or holds a backtick or a line break. argparse prints it and exits 64.
    """
    if not text.strip():
        raise argparse.ArgumentTypeError("empty")
    if text != text.strip():
        raise argparse.ArgumentTypeError(f"`{text}` has leading or trailing whitespace")
    if "`" in text:
        raise argparse.ArgumentTypeError(
            f"`{text}` contains a backtick, which ends the claim trailer's own quoting"
        )
    if any(c in text for c in "\r\n"):
        raise argparse.ArgumentTypeError(
            f"`{text}` contains a line break, so the claim trailer would not parse"
        )
    return WorktreeName(text)


def example_command(args: str) -> str:
    """A complete `findings.py` invocation for a usage error to print."""
    return f"uv run python scripts/dev/findings.py {args}"


def _add_dry_run(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """Add ``--dry-run`` to ``parser``.

    Every subparser gets its own copy so the flag parses on either side of the
    subcommand name — argparse only accepts a parent-parser optional before the
    subcommand token. ``suppress=True`` (used on the subparsers) sets
    ``default=argparse.SUPPRESS`` so an absent subparser flag leaves the top-level
    parser's own default in place instead of overwriting it back to ``False``.
    """
    default = argparse.SUPPRESS if suppress else False
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=default,
        help="print the gh commands, write nothing",
    )


def _add_subcommand_flags(parser: argparse.ArgumentParser) -> None:
    """Add ``--dry-run`` and ``--repo`` to a subcommand's ``parser``.

    ``--repo`` names which repo's `claude` register the subcommand reads and writes. Both
    go on every subparser rather than the root, for the reason `_add_dry_run` gives, with
    ``SUPPRESS`` so an absent flag leaves the root's default in place.
    """
    _add_dry_run(parser, suppress=True)
    parser.add_argument(
        "--repo",
        metavar="OWNER/NAME",
        default=argparse.SUPPRESS,
        help="aim every read and write at another repo's `claude` register (the dotfiles "
        "repo, say); claim, claims, reap and next also judge claims against that repo's "
        "local checkout",
    )


def add_milestone(parser: argparse.ArgumentParser) -> None:
    """Add ``--milestone`` to ``parser``: `milestone.held_issues` filters the read by it."""
    parser.add_argument(
        "--milestone",
        metavar="TITLE",
        help="only the issues this milestone holds, a project's backlog say; `none` for "
        "the issues no open milestone holds",
    )


@dataclasses.dataclass(frozen=True)
class Subcommand:
    """One findings.py subcommand, declared in the module that holds its handler.

    Attributes:
        name: the word after `findings.py`.
        help: its line in `findings.py --help`.
        run: the handler `main` calls with the parsed namespace and the boundaries.
        arguments: adds its own arguments, after the `--dry-run` and `--repo` every
            subcommand takes. None for a subcommand that takes only those two.
        example: one complete invocation, which a usage error prints.
        epilog: the text its own `--help` prints after the arguments.
    """

    name: str
    help: str
    run: Callable[[argparse.Namespace, FindingsTools], int]
    arguments: Callable[[argparse.ArgumentParser], None] | None = None
    example: str | None = None
    epilog: str | None = None

    def add_to(self, sub: argparse._SubParsersAction) -> None:
        """Add this subcommand's parser to findings.py's subparsers."""
        parser = sub.add_parser(
            self.name, help=self.help, example=self.example, epilog=self.epilog
        )
        _add_subcommand_flags(parser)
        if self.arguments:
            self.arguments(parser)


def root_parser(description: str) -> tuple[ArgumentParser, argparse._SubParsersAction]:
    """The top-level parser and the subparsers each `Subcommand.add_to` adds itself to.

    Args:
        description: the top-level ``--help`` banner. Passed in rather than restated here
            so `findings.py`'s own docstring stays the one place that text is written.
    """
    p = ArgumentParser(description=description)
    _add_dry_run(p, suppress=False)
    p.add_argument("--repo", metavar="OWNER/NAME", help="see any subcommand's --help")
    return p, p.add_subparsers(dest="cmd", required=True)
