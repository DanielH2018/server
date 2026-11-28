#!/usr/bin/env python3
"""Replay a window of recorded landings through the landing queue's `schedule`, under each policy.

Run: uv run python scripts/deploy_tools/land_replay.py [--since T] [--until T] [--ran P] [--json]

It reads the window's transition records from Loki, both hosts' in one query, and replays
them under every policy in `land_lib/sim/simulator.py:POLICIES`. The first line says whether
the replay under `--ran`, the policy that served that window, reproduces the window's
recorded total turn wait within `simulator.TOLERANCE`. Then it prints one row for the record
and one for each policy: the total turn wait and its percentiles over the landings, the
percentiles of each landing's time from its first ask to its merge, the merges an hour, the
peak of concurrent CI jobs and the poll gap a pushed grant would remove. A policy that only
moves a take earlier cuts the turn wait without moving the merge.

A landing belongs to the window it started in. The query reads `TAIL_S` past `--until`, so
a landing that started just before it still finishes.

The policy that ran is the queue's code at the time: the race before tickets merged at
2026-11-28 14:52 UTC (`race-6`), and tickets with batches of six since (`tickets-6`). A
window across that time reproduces neither.

Exits 0 when the replay reproduces the record, 1 when it does not or the window holds no
landing, and 75 when Loki cannot be read or returns as many lines as the query's limit.
"""

import dataclasses
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from deploy_tools.land_lib.sim import records, simulator
from diagnostics.probe_lib.core import fetch_parsed, loki_endpoint
from diagnostics.probe_lib.obs_api import loki_query_url
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK, TEMP_FAIL

LOGQL = '{job="syslog", program="landing-annotation"} |= "event=land_transition"'
# A day of both hosts' landings writes about 700 lines; Loki caps a query at 5000.
LIMIT = 5000
TAIL_S = 6 * 3600
_POLICIES = {policy.name: policy for policy in simulator.POLICIES}


def _when(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _loki(start_ns: int, end_ns: int) -> list[str]:
    """Every line `LOGQL` matches from `start_ns` to `end_ns`, oldest first, up to `LIMIT`."""
    base, pin = loki_endpoint()
    url = loki_query_url(
        base, LOGQL, LIMIT, start=start_ns, end=end_ns, direction="forward"
    )
    data = fetch_parsed(url, resolve=pin)
    return [
        line
        for stream in (data.get("data") or {}).get("result") or []
        for _, line in stream.get("values") or []
    ]


def read_lines(
    since: datetime, until: datetime, query: Callable[[int, int], list[str]] = _loki
) -> list[str]:
    """The transition lines from `since` to `TAIL_S` past `until`, read by `query`.

    Raises:
        probe_lib.core.Unreadable: Loki did not answer.
        SystemExit: `TEMP_FAIL`, when Loki returned `LIMIT` lines, which may not be all.
    """
    end = until + timedelta(seconds=TAIL_S)
    lines = query(int(since.timestamp() * 1e9), int(end.timestamp() * 1e9))
    if len(lines) >= LIMIT:
        print(
            f"land_replay: Loki returned {len(lines)} lines, its limit; narrow the window",
            file=sys.stderr,
        )
        raise SystemExit(TEMP_FAIL)
    return lines


def _row(f: simulator.Figures) -> str:
    return (
        f"{f.policy:<11} {f.turn_wait_s:>9} {f.wait_p50_s:>5} {f.wait_p90_s:>5} "
        f"{f.wait_max_s:>5} {f.to_merge_p50_s:>8} {f.to_merge_p90_s:>8} {f.merges:>6} "
        f"{f.merges_per_h:>8} {f.peak_jobs:>9} {f.poll_gap_s:>8}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").splitlines()[0])
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    parser.add_argument(
        "--since",
        type=_when,
        default=today,
        help="the window's start, ISO 8601, UTC unless it names a zone (default: today 00:00 UTC)",
    )
    parser.add_argument(
        "--until", type=_when, help="the window's end (default: a day after --since)"
    )
    parser.add_argument(
        "--ran",
        choices=sorted(_POLICIES),
        default=simulator.POLICIES[0].name,
        help="the policy that served the window, which the record is held to",
    )
    parser.add_argument(
        "--json", action="store_true", help="print one compact JSON object"
    )
    args = parser.parse_args(argv)
    until = args.until or args.since + timedelta(days=1)
    landings = records.landings(
        read_lines(args.since, until), args.since.timestamp(), until.timestamp()
    )
    if not landings:
        print(
            f"no landing started from {args.since:%Y-%m-%d %H:%M} to {until:%Y-%m-%d %H:%M} UTC"
        )
        return FAILED
    record = simulator.figures(simulator.recorded(landings))
    rows = [record] + [
        simulator.figures(simulator.replay(landings, p)) for p in simulator.POLICIES
    ]
    mine = next(r for r in rows if r.policy == args.ran)
    ok = mine.reproduces(record)
    if args.json:
        print(
            json.dumps(
                {
                    "reproduces": ok,
                    "ran": args.ran,
                    "rows": [dataclasses.asdict(r) for r in rows],
                }
            )
        )
        return OK if ok else FAILED
    asks = sum(len(la.asks) for la in landings)
    verdict = "reproduces" if ok else "does not reproduce"
    print(
        f"{len(landings)} landings, {asks} asks, {args.since:%Y-%m-%d %H:%M} to "
        f"{until:%Y-%m-%d %H:%M} UTC: {args.ran} {verdict} the recorded turn wait within "
        f"{simulator.TOLERANCE:.0%} ({mine.turn_wait_s} s against {record.turn_wait_s} s)"
    )
    print(
        f"{'policy':<11} {'turn_wait':>9} {'p50':>5} {'p90':>5} {'max':>5} "
        f"{'merge_p50':>8} {'merge_p90':>8} {'merges':>6} {'merges/h':>8} "
        f"{'peak_jobs':>9} {'poll_gap':>8}"
    )
    for row in rows:
        print(_row(row))
    return OK if ok else FAILED


if __name__ == "__main__":
    sys.exit(main())
