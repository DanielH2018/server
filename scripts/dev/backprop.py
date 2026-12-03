"""Turn production signal that misses its target into findings in the register.

Each signal reads one kind of production signal, finds each subject that recurred past its
budget, and cites the file that owns it. `backprop_lib/register.py` then looks each gap up in
the register and decides one action: open a finding, touch the open one, file a regression of
a fix that did not hold, or skip one the operator already ruled on.

- `alerts`: alerts that fire and clear past their weekly episode budget
  (`backprop_lib/alert_signal.py`).

A dry run is the default and prints the decisions. `--file-findings` carries them out through
`findings.py`, at most `--limit` writes per run.

Typical usage example:

    uv run python scripts/dev/backprop.py alerts
    uv run python scripts/dev/backprop.py alerts --file-findings
"""

import argparse
import json
import sys
from datetime import UTC, datetime

from dev.backprop_lib import alert_signal, register
from lib import cli_help
from lib.exit_codes import PROBE_UNREADABLE

SIGNALS = {"alerts": (alert_signal.run, alert_signal.WHAT)}


def run(ns: argparse.Namespace, now: float | None = None) -> int:
    """Run each named signal within one shared budget, and print its decisions."""
    now = now if now is not None else datetime.now(UTC).timestamp()
    budget = register.Budget(writes=ns.limit, file=ns.file_findings)
    records, lines = [], []
    for name in [ns.signal]:
        runner, what = SIGNALS[name]
        try:
            out = runner(budget, now)
        except (alert_signal.Unreadable, register.Unread) as e:
            print(f"{name}: {e}", file=sys.stderr)
            return PROBE_UNREADABLE
        records += register.as_json(out)
        lines.append(register.report(out, what))
    print(json.dumps(records) if ns.json else "\n\n".join(lines))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = cli_help.ArgumentParser(
        description="Turn production signal that misses its target into findings in the register."
    )
    parser.add_argument("signal", choices=sorted(SIGNALS), help="the signal to read")
    parser.add_argument(
        "--file-findings",
        action="store_true",
        help="carry out the decisions through findings.py; without it, a dry run",
    )
    parser.add_argument(
        "--limit", type=int, default=3, help="the most register writes in one run"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the decisions as JSON"
    )
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
