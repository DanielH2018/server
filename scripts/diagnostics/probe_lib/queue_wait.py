"""The `queue-wait` report: one UTC day's landings against #9667's bar, read from the Landings ledger.

The operator restated the bar on 2026-12-04 (`docs/internal/landing-architecture.md`,
*Queue wait*). A landing's queue wait is its `turn_wait` less its `batched`, the seconds it
spent inside another landing's batch run that tested its own head, and equals `turn_wait` for a
landing with a turn of its own. On a day with `MIN_ATTEMPTS` or more ledger lines, the bar is
met when the merged landings' queue wait, summed, is under `SHARE_BAR` of their `wait_merge`,
summed, and the p90 of their queue wait is under `P90_BAR_S`.

A merged landing is a ledger line with a `wait_merge`, which counts the time before a
renewal too (`fresh.LEDGER_ENV`). A landing that never asked for the turn has no `turn_wait` and a
queue wait of 0. A day is the ledger lines logged from its 00:00 UTC to the next, less the
test PRs the Landings board drops (`TEST_PRS`).

Exit codes: 0 the bar is met, 1 it is not, 3 the day has fewer than `MIN_ATTEMPTS` landing
attempts, and 75 when Loki cannot be read or returns `LIMIT` lines, which may not be all.
"""

import argparse
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from diagnostics.probe_lib.cli_parser import Subcommand
from deploy_tools.land_lib.ledger import LedgerLine, read_annotations
from diagnostics.probe_lib import core
from lib import observability
from lib.obs_api import loki_query_url
from lib.exit_codes import PROBE_FAILED, PROBE_NOT_APPLICABLE, PROBE_OK

LOGQL = '{job="syslog", program="landing-annotation"} |= "event=landing "'
# A day of both hosts' landings writes about 700 lines with the transitions, which this skips.
LIMIT = 5000
MIN_ATTEMPTS = 100
SHARE_BAR = 0.5
P90_BAR_S = 600
# The PRs every Landings board panel drops with `pr !~ "^(939|999|999999|unknown)$"`.
TEST_PRS = frozenset({"939", "999", "999999", "unknown"})


def p90(values: Sequence[int]) -> int:
    """The nearest-rank ninetieth percentile of `values`, 0 for none."""
    return sorted(values)[math.ceil(0.9 * len(values)) - 1] if values else 0


@dataclass(frozen=True)
class Day:
    """One day's landings, as the bar reads them.

    Attributes:
        attempts: Ledger lines logged that day, one per landing attempt.
        queue_s: Every merged landing's queue wait, one entry each.
        arm_to_merge_s: The merged landings' `wait_merge`, summed.
    """

    attempts: int
    queue_s: tuple[int, ...]
    arm_to_merge_s: int

    @property
    def share(self) -> float:
        return sum(self.queue_s) / self.arm_to_merge_s if self.arm_to_merge_s else 0.0

    @property
    def p90_s(self) -> int:
        return p90(self.queue_s)

    def misses(self) -> list[str]:
        """Each part of the bar the day misses, in words; none when it meets the bar."""
        missed = []
        if self.share >= SHARE_BAR:
            missed.append(f"queue wait is {self.share:.0%} of arm-to-merge")
        if self.p90_s >= P90_BAR_S:
            missed.append(f"queue wait p90 is {self.p90_s} s")
        return missed


def queue_wait(line: LedgerLine) -> int:
    """`turn_wait` less the seconds inside a batch run that tested the landing's own head."""
    return max(0, (line.turn_wait or 0) - (line.batched or 0))


def measure(lines: list[LedgerLine]) -> Day:
    counted = [line for line in lines if line.pr not in TEST_PRS]
    merged = [line for line in counted if line.wait_merge is not None]
    return Day(
        attempts=len(counted),
        queue_s=tuple(queue_wait(line) for line in merged),
        arm_to_merge_s=sum(line.wait_merge or 0 for line in merged),
    )


def report(day: date, measured: Day) -> tuple[list[str], int]:
    """The lines `queue-wait` prints for `day`, and its exit code."""
    head = (
        f"{day} UTC: {measured.attempts} landing attempts, {len(measured.queue_s)} merged; "
        f"queue wait {measured.share:.0%} of arm-to-merge (bar under {SHARE_BAR:.0%}), "
        f"p90 {measured.p90_s} s (bar under {P90_BAR_S} s)"
    )
    if measured.attempts < MIN_ATTEMPTS:
        return [head, f"the bar reads a day with {MIN_ATTEMPTS} or more attempts"], (
            PROBE_NOT_APPLICABLE
        )
    missed = measured.misses()
    if missed:
        return [head, *(f"misses the bar: {why}" for why in missed)], PROBE_FAILED
    return [head], PROBE_OK


def _ledger_lines(day: date) -> list[LedgerLine]:
    """The ledger lines both hosts logged on `day`, read from Loki.

    Raises:
        observability.Unreadable: Loki did not answer, or returned `LIMIT` lines.
    """
    start = datetime.combine(day, datetime.min.time(), UTC)
    end = start + timedelta(days=1)
    base, pin = observability.loki_endpoint()
    url = loki_query_url(
        base,
        LOGQL,
        LIMIT,
        start=int(start.timestamp() * 1e9),
        end=int(end.timestamp() * 1e9),
        direction="forward",
    )
    data = observability.CLIENT.parsed(url, resolve=pin)
    if not isinstance(data, dict):
        raise observability.Unreadable(f"Loki answered {str(data)[:300]}")
    rows = core._rows_from_loki(data)
    if len(rows) >= LIMIT:
        raise observability.Unreadable(
            f"Loki returned {len(rows)} lines, its limit, for {day}"
        )
    return read_annotations([text for _, text in rows])


def run_queue_wait(ns: argparse.Namespace) -> int:
    """Print `ns.day`'s landings against the bar, and exit with its verdict."""
    lines, rc = report(ns.day, measure(_ledger_lines(ns.day)))
    print("\n".join(lines))
    return rc


def _arguments(parser: argparse.ArgumentParser) -> None:
    yesterday = (datetime.now(UTC) - timedelta(days=1)).date()
    parser.add_argument(
        "--day",
        type=date.fromisoformat,
        default=yesterday,
        help="the UTC day, YYYY-MM-DD (default yesterday)",
    )


QUEUE_WAIT = Subcommand(
    name="queue-wait",
    summary="one UTC day's landing queue wait from the Landings ledger, against #9667's bar "
    "(exit 1 when the day misses it, 3 for a day with fewer than 100 landing attempts)",
    help="one UTC day's landing queue wait from the Landings ledger, against #9667's "
    "bar; exit 3 for a day with fewer than 100 landing attempts",
    arguments=_arguments,
    run=run_queue_wait,
    exits=("the day meets the bar", "it misses the bar"),
    dry_run=False,
)
