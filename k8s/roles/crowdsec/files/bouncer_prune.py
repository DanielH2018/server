#!/usr/bin/env python3
"""Prune the LAPI bouncer rows every past Traefik pod IP left behind.

LAPI authenticates a bouncer by the pair (API-key hash, client IP). A key it knows arriving
from an IP it has no row for gets a new auto-created row, `<base>@<ip>`, and the old row is
never touched again (`authPlain`, pkg/apiserver/middlewares/v1/api_key.go, v1.8.1). Every
Traefik restart gets a new pod IP, so `k8straefik` had grown to 80 rows by 2026-09-27, each a
valid identity for the same key, and a reader of the base row's `last_pull` saw 2026-08-09.

`cscli bouncers prune --duration` is the only cscli path that removes one auto-created row:
`cscli bouncers delete <name>@<ip>` warns "auto-created and cannot be deleted" and exits 0,
and deleting the parent deletes every child with it. Prune deletes every bouncer, base row
included, whose `last_pull` (or `created_at`, when it never pulled) is older than the
duration. That is safe for exactly one reason and this module exists to check it: LAPI answers
403 only when NO row carries the key. While one row does, a pull from any IP re-creates
`<name>@<ip>` on the spot with a zero stream cursor, so the bouncer gets a full resync
rather than an error. A prune run while no row has pulled inside the window, such as during a
Traefik outage longer than the window, would delete the last row, and the edge would fail its
stream until `updateMaxFailure` turned that into a blanket 403. So a run whose prune leaves no
edge row pulled inside `WINDOW - MARGIN` refuses, and says why.

An edge row is one whose base name is `k8straefik`, or `k8straefik_<digest>`: the configured name
carries a digest of the key (`builder_lib/config.py:env_secret`). LAPI names a new IP's row
after the oldest row holding the key, so both spellings can be live at once.

A base row that stops pulling goes too. Nothing is lost: the image entrypoint adds the
configured name again at every engine start when it is missing, and `api_key` carries no unique
constraint to refuse two rows with one key.

Runs hourly at minute 17 in the `crowdsec-jobs` sidecar of the crowdsec pod, started by
`crowdsec_jobs.py`, which owns the log line. This module owns the decision, and its last stdout
line is the summary. The functions above `main` are pure and are what
`tests/test_bouncer_prune.py` exercises.

Usage:

    python3 /jobs/bouncer_prune.py

Takes no arguments and reads no environment variables. It runs the sidecar's own copy of
`cscli`, which reads the LAPI's database from the shared `crowdsec-db` volume. Exit 0 means it
pruned or had nothing to prune. Exit 1 means it refused or a cscli call failed, and the last
stdout line says why. `-h` and `--help` print this text and exit 0.
"""

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import crowdsec_jobs

EDGE_BOUNCER = "k8straefik"
CSCLI = "/tools/cscli"
# The plugin pulls every 60s and the longest silent gap is 1200s; an hour is three times that, so a
# restarted pod's old row is gone within two hours.
WINDOW = timedelta(minutes=60)
# The survivor must have pulled this much inside the window so the seconds between list and prune
# cannot age it out.
MARGIN = timedelta(minutes=10)
# `logger` truncates a message at 1 KiB, and the first run deletes about 80 rows.
LISTED = 10


def aware_time(raw: str) -> datetime:
    """A cscli JSON timestamp (Go RFC3339Nano) as an aware datetime.

    `fromisoformat` takes the `Z` and truncates nanoseconds to microseconds on Python 3.11+.

    Raises:
        ValueError: `raw` does not parse, or has no UTC offset and would read as local time.
    """
    when = datetime.fromisoformat(raw)
    if when.tzinfo is None:
        raise ValueError(f"timestamp {raw!r} has no UTC offset")
    return when


def parse_time(raw: str | None) -> datetime | None:
    """`aware_time(raw)`, or None for a null."""
    return aware_time(raw) if raw else None


def last_seen(row: Mapping) -> datetime:
    """What `QueryBouncersInactiveSince` compares: `last_pull`, else `created_at`."""
    return parse_time(row.get("last_pull")) or aware_time(row["created_at"])


def base_name(name: str) -> str:
    """`k8straefik@10.42.0.207` -> `k8straefik`; LAPI's own `baseBouncerName` strips the same."""
    return name.split("@", 1)[0]


def is_edge(name: str, edge: str = EDGE_BOUNCER) -> bool:
    """Whether the row `name` is the edge's: `edge` or `edge_<digest>`, with or without `@<ip>`."""
    base = base_name(name)
    return base == edge or base.startswith(f"{edge}_")


def pull_times(rows: Sequence[Mapping]) -> dict[str, datetime]:
    """Each row's raw `last_pull` mapped to its parsed time, for the rows that ever pulled."""
    return {r["last_pull"]: t for r in rows if (t := parse_time(r.get("last_pull")))}


@dataclass
class Plan:
    prune: list[str]
    refused: str = ""


def report(
    before: Sequence[Mapping], after: Sequence[Mapping], edge: str = EDGE_BOUNCER
) -> str:
    """The summary line, read from the list taken AFTER the prune rather than from the plan.

    It names the rows that actually went and the edge rows left, with the oldest `last_pull`
    among them: the number to compare with the live Traefik pod's start.
    """
    gone = sorted({r["name"] for r in before} - {r["name"] for r in after})
    left = [r for r in after if is_edge(r["name"], edge)]
    pulled = pull_times(left)
    oldest = min(pulled, key=pulled.__getitem__, default="none")
    state = f"{len(left)} {edge} rows left, oldest last pull {oldest}"
    if not gone:
        return f"nothing pruned; {state}"
    more = f" and {len(gone) - LISTED} more" if len(gone) > LISTED else ""
    return f"pruned {len(gone)} rows: {','.join(gone[:LISTED])}{more}; {state}"


def plan(
    rows: Sequence[Mapping],
    now: datetime,
    window: timedelta = WINDOW,
    margin: timedelta = MARGIN,
    edge: str = EDGE_BOUNCER,
) -> Plan:
    """What `cscli bouncers prune -d <window>` would delete from `rows`, and whether that is safe."""
    cutoff = now - window
    prune = sorted(r["name"] for r in rows if last_seen(r) < cutoff)
    pulled = pull_times([r for r in rows if is_edge(r["name"], edge)])
    newest = max(pulled, key=pulled.__getitem__, default=None)
    if newest is None or pulled[newest] < cutoff + margin:
        return Plan(
            prune,
            f"refusing to prune: no {edge} row pulled in the last "
            f"{int((window - margin).total_seconds() // 60)}m (newest {newest or 'never'}), so the prune "
            "could delete the last row holding its key",
        )
    return Plan(prune)


def run(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def cscli(runner: Callable[[list[str]], str], *args: str) -> str:
    return runner([CSCLI, *args])


def main(runner: Callable[[list[str]], str] = run, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    rows = json.loads(cscli(runner, "bouncers", "list", "-o", "json") or "[]")
    decided = plan(rows, now)
    if decided.refused:
        print(decided.refused)
        return 1
    if not decided.prune:
        print(report(rows, rows))
        return 0
    minutes = int(WINDOW.total_seconds() // 60)
    cscli(runner, "bouncers", "prune", "-d", f"{minutes}m", "--force")
    after = json.loads(cscli(runner, "bouncers", "list", "-o", "json") or "[]")
    print(report(rows, after))
    return 0


if __name__ == "__main__":
    crowdsec_jobs.entrypoint(main, __doc__)
