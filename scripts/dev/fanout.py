#!/usr/bin/env python3
"""The issue-fanout tooling: place batches, wait on them, run a review unit, sum the reviews.

Usage::

    fanout.py place read
    fanout.py place launch --batch 1345,1386 [--batch 1288] [--host daniel-box] [--no-review]
    fanout.py place status <run-id>
    fanout.py board
    fanout.py probe [--describe] <run-id>...
    fanout.py headroom [--describe] [--batches N] [--host HOST]
    fanout.py review --batch 1345-1386 --repo DanielH2018/server < .fanout/brief.md
    fanout.py stats [--dir DIR ...] [--since YYYY-MM-DD] [--json]
    fanout.py land-server [--dry-run]

`fanout.py <command> --help` prints that command's own options. Each command's logic is one
module under `fanout_lib/`, named in `COMMANDS`. This file imports only the module the command
names: `review` and `place clean-one` run under `uv run --no-project`, which installs nothing,
so no other command's imports may reach them.
"""

import argparse
import importlib
import sys


from lib.cli_help import ArgumentParser
from lib.exit_codes import USAGE_ERROR

LIB = "dev.fanout_lib"

COMMANDS = (
    ("place", "place", "place, claim, watch, stop and clean fan-out batches"),
    ("probe", "wait_probe", "the `fanout` source for cc-wait"),
    ("headroom", "headroom_probe", "the `fanout-headroom` source for cc-wait"),
    (
        "review",
        "review_unit",
        "run one `launch --review` batch: implement, review, fix, land",
    ),
    ("stats", "review_stats", "sum the fan-out review records"),
    (
        "land-server",
        "autoland",
        "say who each finished daniel-server batch's PR waits on",
    ),
    (
        "board",
        "batch_board",
        "each standing batch's state and phase as JSON, for deploy-ui",
    ),
)

MODULES = {name: f"{LIB}.{module}" for name, module, _ in COMMANDS}


def _parser() -> argparse.ArgumentParser:
    p = ArgumentParser(
        prog="fanout.py",
        description=(__doc__ or "").partition("\n")[0],
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"  {name:<13}{text}" for name, _, text in COMMANDS),
    )
    p.add_argument("command", choices=list(MODULES))
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv or argv[0] not in MODULES:
        # `--help` exits 0 with the command list; anything else is a usage error, exit 64.
        _parser().parse_args(argv[:1])
        return USAGE_ERROR
    return importlib.import_module(MODULES[argv[0]]).main(argv[1:])


if __name__ == "__main__":
    sys.exit(main())
