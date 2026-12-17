#!/usr/bin/env python3
"""Fail on a duplicated block of non-test Python that the baseline does not hold.

Run from the repo root, as the nightly sweep (`.github/workflows/pytest-sweep.yml`) does:

    uvx --python 3.13 "scb-check==$SCB_CHECK_VERSION" check \
        --config scripts/dev/duplicate_blocks.toml --disable-sg \
        --min-duplicate-lines 10 . > scb.txt
    uv run python scripts/dev/duplicate_blocks.py scb.txt [--write]

`SCB_CHECK_VERSION` is the pin in the `env:` of pytest-sweep.yml's `checks` job. REPORT is
scb-check's human-readable
output. Only its `duplicate-structure:` entries are read:
`--output-format json` carries scores, not clone locations, and scb-check exits 1 on any
finding of any kind, so neither its JSON nor its exit code can grade this check.

The baseline, `duplicate_blocks_baseline.txt` beside this script, takes the module length
ratchet's shape: `<path> <instances>`, one line per file, sorted. A count is the number of
duplicated-block instances in that file, and a file absent from the list holds none. Line
numbers are not recorded, because any edit above a block would move them. A file whose count
rises past its line fails; a file whose count falls is printed as advice, with the line to
write, and does not fail. `--write` rewrites the list from REPORT, keeping its comment header.
A false hit, such as two functions that hold different data in the same shape, belongs in the
baseline.

Exits 0 when no file is over its line, and 1 when one is or REPORT holds no duplicated-block
entry. This tree always holds some, so a report without one means scb-check failed before
scanning or changed its output format; `--write` refuses it too, rather than empty the list.
"""

import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from lib.cli_help import ArgumentParser

BASELINE = Path(__file__).with_name("duplicate_blocks_baseline.txt")
_HEADER = "duplicate-structure:"
_INSTANCE = re.compile(r"^\s*┌─ (?P<path>[^\s:]+):\d+$")


def block_counts(report: str) -> Counter[str]:
    """The number of duplicated-block instances per file in scb-check's human output.

    scb-check separates its entries with a blank line and opens each clone group's entry with
    a `duplicate-structure:` line, then one `┌─ <path>:<line>` line per instance. Every other
    entry kind (a slop rule, a complexity warning) is skipped.
    """
    counts: Counter[str] = Counter()
    for entry in report.split("\n\n"):
        lines = entry.strip("\n").splitlines()
        if not lines or not lines[0].startswith(_HEADER):
            continue
        for line in lines[1:]:
            if match := _INSTANCE.match(line):
                counts[match["path"]] += 1
    return counts


@dataclass(frozen=True)
class Baseline:
    """The accepted instance count per file, and the comment header the list file opens with."""

    counts: Mapping[str, int]
    header: str = ""

    @classmethod
    def parse(cls, text: str) -> "Baseline":
        header = []
        counts = {}
        for line in text.splitlines():
            if line.startswith("#") or not line.strip():
                if not counts:
                    header.append(line)
                continue
            path, count = line.split()
            counts[path] = int(count)
        return cls(counts, "".join(f"{line}\n" for line in header))

    def render(self, counts: Mapping[str, int]) -> str:
        """The list file holding `counts` under this baseline's header."""
        return self.header + "".join(
            f"{path} {counts[path]}\n" for path in sorted(counts)
        )


@dataclass(frozen=True)
class Comparison:
    """How a scan's counts stand against the baseline, as `(path, found, listed)` rows."""

    over: list[tuple[str, int, int]]
    under: list[tuple[str, int, int]]

    @classmethod
    def of(cls, found: Mapping[str, int], baseline: Baseline) -> "Comparison":
        rows = [
            (path, found.get(path, 0), baseline.counts.get(path, 0))
            for path in sorted(set(found) | set(baseline.counts))
        ]
        return cls(
            over=[row for row in rows if row[1] > row[2]],
            under=[row for row in rows if row[1] < row[2]],
        )


def main(argv: Sequence[str] = (), baseline_path: Path = BASELINE) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    parser.add_argument("report", type=Path, metavar="REPORT")
    parser.add_argument(
        "--write", action="store_true", help="rewrite the baseline from REPORT"
    )
    args = parser.parse_args(list(argv))
    found = block_counts(args.report.read_text(encoding="utf-8"))
    if not found:
        print(
            f"{args.report} holds no duplicated-block entry: scb-check did not scan the "
            "tree, or its output format changed"
        )
        return 1
    baseline = Baseline.parse(baseline_path.read_text(encoding="utf-8"))
    if args.write:
        baseline_path.write_text(baseline.render(found), encoding="utf-8")
        print(f"wrote {len(found)} files to {baseline_path}")
        return 0
    result = Comparison.of(found, baseline)
    print(
        f"{sum(found.values())} duplicated-block instances in {len(found)} files; "
        f"{len(result.over)} over the baseline, {len(result.under)} under it"
    )
    if result.over:
        print("\nover the baseline (remove the copy, or add the line with --write):")
        for path, count, listed in result.over:
            print(f"  {path} {count} (baseline {listed})")
    if result.under:
        print("\nunder the baseline (lower the line to the count, or delete it at 0):")
        for path, count, listed in result.under:
            print(f"  {path} {count} (baseline {listed})")
    return 1 if result.over else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
