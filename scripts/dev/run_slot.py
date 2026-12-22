#!/usr/bin/env python3
"""Run a heavy command in one of daniel-box's test slots, or show who holds them.

    uv run python scripts/dev/run_slot.py -- pyright     # wait for a slot, then run pyright
    uv run python scripts/dev/run_slot.py --status       # the holders and MemAvailable

A pytest run takes its slot by itself (`tests/slot_gate.py`), so it needs no wrapper. On a host
other than daniel-box the command runs at once. `scripts/lib/run_slots.py` has the rule.

Exit codes: the command's own, 127 when it does not exist, and 64 for bad arguments.
"""

import subprocess
import sys

from lib import run_slots
from lib.cli_help import ArgumentParser
from lib.exit_codes import OK


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(
        description=__doc__, example="scripts/dev/run_slot.py -- pyright"
    )
    parser.add_argument(
        "--status", action="store_true", help="print the slots' holders"
    )
    parser.add_argument("command", nargs="*", help="the command to run, after --")
    args = parser.parse_args(argv)
    if args.status == bool(args.command):
        parser.error("give either --status or a command after --")
    if args.status:
        print(run_slots.status(run_slots.slot_dir()))
        return OK
    with run_slots.hold(lambda line: print(line, file=sys.stderr, flush=True)):
        try:
            return subprocess.run(args.command, check=False).returncode
        except FileNotFoundError as exc:
            print(exc, file=sys.stderr)
            return 127


if __name__ == "__main__":
    sys.exit(main())
