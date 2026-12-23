#!/usr/bin/env python3
"""Record what each test module depends on, and say which modules a diff can affect.

A pull request's CI run executes only the test modules its diff can affect. The table
that decides this is `affected_tests.json`, which `lib/suite_tables.py` keeps outside git.
`record` writes it and `pytest_shard.py --changed-since` reads it. `select` fetches the
stored table and prints the same answer for a diff you name.

`record` runs each module alone under `strace`, so the table holds what the kernel saw the
module's process tree read: `affected_lib/record.py` has how, and `affected_lib/table.py` has
the selection rule and what a row can miss. It needs `strace` on the host, and it runs test
modules, so it takes long: all of them took 1,768 to 3,537s at four jobs on a hosted runner. The
`tables` job of `.github/workflows/pytest-sweep.yml` records them all once a day.

Usage:
    uv run python scripts/dev/affected_tests.py record                     # every module
    uv run python scripts/dev/affected_tests.py record tests/repo/test_x.py  # these rows only
    uv run python scripts/dev/affected_tests.py select --base origin/master
    uv run python scripts/dev/affected_tests.py select --base HEAD^1 --list
"""

import argparse
import shutil
import sys
import time
from collections import Counter
from datetime import UTC, datetime


from dev import pytest_shard
from dev.affected_lib import record, table
from lib import suite_tables
from lib.cli_help import ArgumentParser
from lib.git import git
from lib.repo_paths import REPO

# A full record that gives rows to less of the census than this is broken, and is not written.
MIN_ROW_SHARE = 0.9


def _record(args: argparse.Namespace) -> int:
    if shutil.which("strace") is None:
        print(
            "affected_tests: error: strace is not installed, so no module can be traced",
            file=sys.stderr,
        )
        return 1
    census = pytest_shard.census()
    if unknown := sorted(set(args.modules) - set(census)):
        print(
            "affected_tests: error: not a committed test file under testpaths: "
            + ", ".join(unknown),
            file=sys.stderr,
        )
        return 1
    rows = table.load() if args.modules else table.Table()
    queue = args.modules or census
    start = time.monotonic()
    recorded, refused = record.refresh(rows, queue, REPO, jobs=args.jobs)
    broken = not args.modules and len(recorded) < MIN_ROW_SHARE * len(census)
    if not broken:
        if not args.modules:
            rows.recorded_at = datetime.now(UTC).isoformat(timespec="seconds")
            rows.commit = git("rev-parse", "HEAD", cwd=REPO).stdout.strip()
        table.dump(rows)
    print(
        f"recorded {len(recorded)} of {len(queue)} row(s) in "
        f"{time.monotonic() - start:.0f}s; {len(rows.rows)} of {len(census)} modules have a row"
    )
    for reason, count in sorted(Counter(refused.values()).items()):
        names = sorted(m for m, r in refused.items() if r == reason)
        print(f"  no row, {reason} ({count}): {', '.join(names)}")
    if broken:
        print(
            f"affected_tests: error: under {MIN_ROW_SHARE:.0%} of the modules got a row, "
            "so no table was written",
            file=sys.stderr,
        )
        return 1
    return 0


def _select(args: argparse.Namespace) -> int:
    print(suite_tables.fetch())
    selection = pytest_shard.affected(args.base)
    scope = "the whole census" if selection.full else "selected"
    print(f"{len(selection.modules)} module(s), {scope}: {selection.reason}")
    if args.list:
        print("\n".join(selection.modules))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="trace test modules and write their rows")
    rec.add_argument(
        "modules", nargs="*", metavar="MODULE", help="record only these modules"
    )
    rec.add_argument(
        "--jobs", type=int, default=4, help="modules traced at once (default 4)"
    )
    rec.set_defaults(run=_record)
    sel = sub.add_parser(
        "select", help="print what the diff from a base to HEAD selects"
    )
    sel.add_argument(
        "--base", required=True, metavar="REF", help="the commit to diff from"
    )
    sel.add_argument(
        "--list", action="store_true", help="also print each selected module"
    )
    sel.set_defaults(run=_select)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
