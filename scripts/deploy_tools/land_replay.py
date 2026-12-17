#!/usr/bin/env python3
"""Replay a window of recorded landings through the landing queue's `schedule`, under each policy.

Run: uv run python scripts/deploy_tools/land_replay.py [--since T] [--until T] [--ran P] [--json]

It reads the window's transition records and Landings ledger lines from Loki, both hosts'
in one query, and the window's GitHub Actions runs, an hour at a time from `ACTIONS_LEAD_S`
before it. It replays them under every policy in `land_lib/sim/simulator.py:POLICIES`. A
policy that counts the jobs in flight counts every run but a batch's, which the replay starts
itself; the `peak_jobs` column counts the landings' runs alone.
The first line says whether the replay under `--ran`, the policy that served that window,
reproduces the `turn_wait` the window's ledger lines recorded, within `figures.TOLERANCE`.
A landing that hands off is paired with the ledger line of the fresh checkout's landing that
continues it. A landing whose ledger line holds no `turn_wait`, such as a hand-off logged
before that line carried its parent's wait (2026-12-02), counts on neither side. Then it prints one row for the record and one for each policy: the
total turn wait and its percentiles over the landings, the percentiles of each landing's time
from its first ask to its merge, the merges an hour, the peak of concurrent CI jobs and the poll gap a pushed grant would remove. The jobs are counted by `jobs.RUN_JOBS`. A policy that only
moves a take earlier cuts the turn wait without moving the merge.

A landing belongs to the window it started in. The query reads `TAIL_S` past `--until`, so
a landing that started just before it still finishes. It reads `TAIL_S` before `--since` too:
the landings that started then are replayed as context, so a serial landing still running at
`--since` bars the window's first landings, and none of their own figures count.

The policy that ran is the queue's code at the time: the race before tickets merged at
2026-11-28 14:52 UTC (`race-6`), tickets with batches of six until the capped `next` grant
merged at 2026-11-29 00:32 UTC (`tickets-6`), and `pipelined-capped-6` since. `--ran`
defaults to the policy that served the queue at `--since` (`SERVED_FROM`). A window across
either time reproduces no policy.

Exits 0 when the replay reproduces the ledger, 1 when it does not or the window holds no
landing, and 75 when Loki or GitHub cannot be read or returns as many lines as its query's
limit.
"""

import dataclasses
import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from deploy_tools.land_lib.sim import figures, jobs, records, simulator
from lib.observability import CLIENT, Unreadable, loki_endpoint
from lib.obs_api import loki_query_url
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK, TEMP_FAIL
from lib.gh import gh
from lib.json_types import (
    JsonValue,
    as_list,
    as_object,
    as_object_list,
    object_or_empty,
    text_or,
)

# The transition lines and the Landings ledger lines, which both writers log under one tag.
LOGQL = (
    '{job="syslog", program="landing-annotation"} |~ "event=(land_transition|landing) "'
)
# A day of both hosts' landings writes about 700 lines; Loki caps a query at 5000.
LIMIT = 5000
TAIL_S = 6 * 3600
# GitHub lists at most 1000 runs for a query filtered by `created`, so the runs are read an
# hour at a time.
ACTIONS_LIMIT = 1000
# A run created this long before the replay's first landing may still be in flight as it runs.
ACTIONS_LEAD_S = 3600
# The branch a landing pushes its batch to (`batch_stack._stack`); the replay starts its runs.
_BATCH_BRANCH = "queue/"
_CI_WORKFLOW = "CI"
_ACTIONS_JQ = ".workflow_runs[] | {name, head_branch, run_started_at, updated_at}"
_POLICIES = {policy.name: policy for policy in simulator.POLICIES}
# When each policy began to serve the queue, oldest first.
SERVED_FROM = (
    (datetime(2026, 11, 28, 14, 52, tzinfo=UTC), "tickets-6"),
    (datetime(2026, 11, 29, 0, 32, tzinfo=UTC), "pipelined-capped-6"),
)
_FIRST_SERVED = "race-6"


def served(at: datetime) -> str:
    """The name of the policy that served the queue at `at`."""
    return next(
        (name for start, name in reversed(SERVED_FROM) if at >= start), _FIRST_SERVED
    )


def _when(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _loki(start_ns: int, end_ns: int) -> list[str]:
    """Every line `LOGQL` matches from `start_ns` to `end_ns`, oldest first, up to `LIMIT`."""
    base, pin = loki_endpoint()
    url = loki_query_url(
        base, LOGQL, LIMIT, start=start_ns, end=end_ns, direction="forward"
    )
    return loki_lines(CLIENT.parsed(url, resolve=pin))


def loki_lines(response: JsonValue) -> list[str]:
    """The log lines of a Loki `query_range` response, oldest first.

    Raises:
        ValueError: `response` is not a JSON object, so it cannot be read as an empty window.
    """
    data = as_object(response, "Loki response")
    streams = as_object_list(
        object_or_empty(data.get("data")).get("result"), "loki result"
    )
    return [
        text_or(as_list(entry, "loki entry")[1])
        for stream in streams
        for entry in as_list(stream.get("values") or [], "loki values")
    ]


def read_lines(
    since: datetime, until: datetime, query: Callable[[int, int], list[str]] = _loki
) -> list[str]:
    """The transition lines from `TAIL_S` before `since` to `TAIL_S` past `until`, read by `query`.

    Raises:
        Unreadable: Loki did not answer.
        SystemExit: `TEMP_FAIL`, when Loki returned `LIMIT` lines, which may not be all.
    """
    start = since - timedelta(seconds=TAIL_S)
    end = until + timedelta(seconds=TAIL_S)
    lines = query(int(start.timestamp() * 1e9), int(end.timestamp() * 1e9))
    if len(lines) >= LIMIT:
        print(
            f"land_replay: Loki returned {len(lines)} lines, its limit; narrow the window",
            file=sys.stderr,
        )
        raise SystemExit(TEMP_FAIL)
    return lines


def _actions(start: datetime, end: datetime) -> list[str]:
    """The Actions runs created from `start` to a second before `end`, one JSON object a line.

    Raises:
        Unreadable: gh failed.
    """
    created = (
        f"{start:%Y-%m-%dT%H:%M:%SZ}..{end - timedelta(seconds=1):%Y-%m-%dT%H:%M:%SZ}"
    )
    path = f"repos/{{owner}}/{{repo}}/actions/runs?created={created}&per_page=100"
    try:
        done = gh("api", "--paginate", path, "--jq", _ACTIONS_JQ)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise Unreadable(f"gh api {path} failed: {exc}") from exc
    return done.stdout.splitlines()


def actions_run(line: str) -> jobs.ActionsRun | None:
    """The run one line of `_actions` names, or None for a run of a batch's branch."""
    run = as_object(json.loads(line), "Actions run")
    if text_or(run.get("head_branch")).startswith(_BATCH_BRANCH):
        return None
    return jobs.ActionsRun(
        _when(text_or(run.get("run_started_at"))).timestamp(),
        _when(text_or(run.get("updated_at"))).timestamp(),
        run.get("name") == _CI_WORKFLOW,
    )


def read_actions(
    since: datetime,
    until: datetime,
    query: Callable[[datetime, datetime], list[str]] = _actions,
) -> list[jobs.ActionsRun]:
    """The Actions runs created from `ACTIONS_LEAD_S` before the context's start to `TAIL_S` past `until`.

    The context starts `TAIL_S` before `since`, as `read_lines` reads it.

    Raises:
        Unreadable: GitHub did not answer.
        SystemExit: `TEMP_FAIL`, when an hour's query returned `ACTIONS_LIMIT` runs, which may
            not be all.
    """
    start = since - timedelta(seconds=TAIL_S + ACTIONS_LEAD_S)
    end = until + timedelta(seconds=TAIL_S)
    runs = []
    while start < end:
        stop = min(start + timedelta(hours=1), end)
        lines = query(start, stop)
        if len(lines) >= ACTIONS_LIMIT:
            print(
                f"land_replay: GitHub listed {len(lines)} Actions runs created from "
                f"{start:%Y-%m-%d %H:%M} UTC, its limit; the hour's runs may not all be read",
                file=sys.stderr,
            )
            raise SystemExit(TEMP_FAIL)
        runs += [run for line in lines if (run := actions_run(line))]
        start = stop
    return runs


def _row(f: figures.Figures) -> str:
    return (
        f"{f.policy:<18} {f.turn_wait_s:>9} {f.wait_p50_s:>5} {f.wait_p90_s:>5} "
        f"{f.wait_max_s:>5} {f.to_merge_p50_s:>8} {f.to_merge_p90_s:>8} {f.merges:>6} "
        f"{f.merges_per_h:>8} {f.peak_jobs:>9} {f.poll_gap_s:>8}"
    )


def main(
    argv: list[str] | None = None,
    query: Callable[[int, int], list[str]] = _loki,
    actions: Callable[[datetime, datetime], list[str]] = _actions,
) -> int:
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
        help="the policy that served the window, which the record is held to "
        "(default: the one that served the queue at --since)",
    )
    parser.add_argument(
        "--json", action="store_true", help="print one compact JSON object"
    )
    args = parser.parse_args(argv)
    until = args.until or args.since + timedelta(days=1)
    ran = args.ran or served(args.since)
    landings = records.landings(
        read_lines(args.since, until, query), args.since.timestamp(), until.timestamp()
    )
    window = [la for la in landings if not la.context]
    if not window:
        print(
            f"no landing started from {args.since:%Y-%m-%d %H:%M} to {until:%Y-%m-%d %H:%M} UTC"
        )
        return FAILED
    runs = read_actions(args.since, until, actions)
    days = [simulator.replay(landings, p, runs) for p in simulator.POLICIES]
    held = figures.check(landings, next(d for d in days if d.name == ran))
    rows = [figures.figures(d) for d in [figures.recorded(landings), *days]]
    ok = held.reproduces
    if args.json:
        print(
            json.dumps(
                {
                    "reproduces": ok,
                    "ran": ran,
                    "check": dataclasses.asdict(held),
                    "rows": [dataclasses.asdict(r) for r in rows],
                }
            )
        )
        return OK if ok else FAILED
    asks = sum(len(la.asks) for la in window)
    verdict = "reproduces" if ok else "does not reproduce"
    print(
        f"{len(window)} landings, {asks} asks, {args.since:%Y-%m-%d %H:%M} to "
        f"{until:%Y-%m-%d %H:%M} UTC: {ran} {verdict} the ledger's turn_wait within "
        f"{figures.TOLERANCE:.0%} ({held.replayed_s} s against {held.ledger_s} s over "
        f"{held.landings} landings)"
    )
    print(
        f"{'policy':<18} {'turn_wait':>9} {'p50':>5} {'p90':>5} {'max':>5} "
        f"{'merge_p50':>8} {'merge_p90':>8} {'merges':>6} {'merges/h':>8} "
        f"{'peak_jobs':>9} {'poll_gap':>8}"
    )
    for row in rows:
        print(_row(row))
    return OK if ok else FAILED


if __name__ == "__main__":
    sys.exit(main())
