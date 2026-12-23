"""Turn production signal that misses its target into findings in the register.

Each signal reads one kind of production signal, finds each subject that recurred past its
budget, and cites the file that owns it. `backprop_lib/register.py` then looks each gap up in
the register and decides one action: open a finding, touch the open one and refresh its body's
detail, file a regression of a fix that did not hold, or skip one the operator already ruled on.

- `alerts`: alerts that fire and clear past their weekly episode budget
  (`backprop_lib/alert_signal.py`).
- `landings`: a failing landing verdict that ends several PRs' landings
  (`backprop_lib/landing_signal.py`).
- `sweep`: a file that tests keep failing in on the nightly sweep
  (`backprop_lib/sweep_signal.py`).
- `hooks`: a Claude Code hook matcher whose runs keep reporting errors
  (`backprop_lib/hook_signal.py`).
- `autofix`: a reason that keeps making autofix-bridge blocklist releases
  (`backprop_lib/autofix_signal.py`).
- `triage`: an alert that keeps falling with no triage route in `poll_routes`
  (`backprop_lib/triage_signal.py`).
- `all`: every signal in turn, within one budget of register reads.

A dry run is the default and prints the decisions. `--file-findings` carries them out through
`findings.py`, at most `--limit` writes per signal.

Typical usage example:

    uv run python scripts/dev/backprop.py all
    uv run python scripts/dev/backprop.py alerts --file-findings
"""

import argparse
import json
import sys
from datetime import UTC, datetime

from dev.backprop_lib import (
    alert_signal,
    autofix_signal,
    hook_signal,
    landing_signal,
    register,
    sweep_signal,
    triage_signal,
)
from lib import cli_help
from lib.exit_codes import FAILED, PROBE_UNREADABLE

SIGNALS = {
    "alerts": (alert_signal.run, alert_signal.WHAT),
    "landings": (landing_signal.run, landing_signal.WHAT),
    "sweep": (sweep_signal.run, sweep_signal.WHAT),
    "hooks": (hook_signal.run, hook_signal.WHAT),
    "autofix": (autofix_signal.run, autofix_signal.WHAT),
    "triage": (triage_signal.run, triage_signal.WHAT),
}
UNREADABLE = (
    alert_signal.Unreadable,
    landing_signal.Unreadable,
    sweep_signal.Unreadable,
    hook_signal.Unreadable,
    autofix_signal.Unreadable,
    triage_signal.Unreadable,
    register.Unread,
)


def run(ns: argparse.Namespace, now: float | None = None) -> int:
    """Run each named signal within one shared read budget, and print its decisions.

    A signal whose source cannot be read is reported and the rest still run.

    Returns:
        1 when a register write failed in any signal, else PROBE_UNREADABLE when a source was
        unread, else 0. The unit pages on either non-zero code.
    """
    now = now if now is not None else datetime.now(UTC).timestamp()
    budget = register.Budget(writes=ns.limit, file=ns.file_findings)
    records, lines, unread, failed = [], [], [], False
    for name in sorted(SIGNALS) if ns.signal == "all" else [ns.signal]:
        runner, what = SIGNALS[name]
        budget.writes = ns.limit
        try:
            out = runner(budget, now)
        except UNREADABLE as e:
            unread.append(name)
            lines.append(f"{name}: unreadable: {e}")
            continue
        failed = failed or out.failed
        records += register.as_json(out)
        lines.append(register.report(out, what))
    print(json.dumps(records) if ns.json else "\n\n".join(lines))
    if failed:
        return FAILED
    return PROBE_UNREADABLE if unread else 0


def main(argv: list[str] | None = None) -> int:
    parser = cli_help.ArgumentParser(
        description="Turn production signal that misses its target into findings in the register."
    )
    parser.add_argument(
        "signal",
        choices=[*sorted(SIGNALS), "all"],
        help="the signal to read, or all of them",
    )
    parser.add_argument(
        "--file-findings",
        action="store_true",
        help="carry out the decisions through findings.py; without it, a dry run",
    )
    parser.add_argument(
        "--limit", type=int, default=3, help="the most register writes per signal"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the decisions as JSON"
    )
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
