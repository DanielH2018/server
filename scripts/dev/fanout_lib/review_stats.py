"""Sum the fan-out review records into what the review costs and what it finds.

- `outcomes`: how the batches ended.
- `base`: the PR's new tests that pass with its code changes taken out
  (`fanout_lib.review.base_check`).
- `test_findings`: the reviewer's `test` findings at the confidence floor or more, by subkind.
- `design_findings`: the reviewer's `design` findings at any confidence (`raised`), and those
  the fix round took from the record's `actionable` list (`acted_on`). ADR-0038 revisits the
  category while under one in five is acted on.
- `verdicts`: the token of the batch's last landing `VERDICT:` line; `none` for a landing that
  printed none, `not-run` for a batch that ran no landing.
- `spend` and `median_cost`: a batch's cost is its first record's plus its resumed units'.

`--by-rung` prints the measures once per implementer rung (`<model>-<effort>`) and the model
version its implement phase ran on, taken from the batch's first record. A record that names no
version counts under the rung alone, and one that names no implementer under `unknown`.

A record keeps the keys its pipeline wrote, and a key this module does not name is not read.

The records live under each user's `~/.local/state/fanout-review/`, so pass `--dir` once per
user whose batches should count.

Usage::

    fanout.py stats [--dir DIR ...] [--since YYYY-MM-DD] [--by-rung] [--json]
"""

import json
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path


from dev.fanout_lib.land_result import VERDICT_LINE
from dev.fanout_lib.record_store import STATE_DIR
from dev.fanout_lib.review.api import CONFIDENCE_FLOOR
from lib.cli_help import ArgumentParser

# `<batch>-<YYYYMMDDTHHMMSSZ>.json`, as `Pipeline._save` names a record.
_STAMP = re.compile(r"-(\d{8})T\d{6}Z\.json$")


def load(dirs: list[Path], since: str = "") -> list[dict]:
    """Every readable record under `dirs` saved on or after `since` (`YYYY-MM-DD`)."""
    cut = since.replace("-", "")
    records = []
    for directory in dirs:
        for path in sorted(directory.glob("*.json")):
            stamp = _STAMP.search(path.name)
            if not stamp or stamp.group(1) < cut:
                continue
            try:
                record = json.loads(path.read_text())
            except OSError, ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def summarize(rows: list[dict]) -> dict:
    """The measures above over `rows`."""
    return _measures(*_batches(rows))


def by_rung(rows: list[dict]) -> dict[str, dict]:
    """`summarize` over each implementer rung's batches, keyed by rung and model version."""
    batches, orphans = _batches(rows)
    rungs: dict[str, tuple[list[list[dict]], list[dict]]] = defaultdict(
        lambda: ([], [])
    )
    for batch in batches:
        rungs[_rung(batch[0])][0].append(batch)
    for record in orphans:
        rungs[_rung(record)][1].append(record)
    return {name: _measures(*rungs[name]) for name in sorted(rungs)}


def _measures(batches: list[list[dict]], orphans: list[dict]) -> dict:
    rows = [r for batch in batches for r in batch] + orphans
    costs = [sum(_cost(r) for r in batch) for batch in batches]
    spend = sum(costs) + sum(_cost(r) for r in orphans)
    findings = Counter(
        f.get("subkind") or "unspecified"
        for r in rows
        for f in r.get("findings") or []
        if f.get("category") == "test"
        and float(f.get("confidence") or 0) >= CONFIDENCE_FLOOR
    )
    firsts = [batch[0] for batch in batches]
    design = {
        "raised": _design(r.get("findings") for r in rows),
        "acted_on": _design(r.get("actionable") for r in rows),
    }
    return {
        "batches": len(batches),
        "outcomes": dict(Counter(r.get("outcome") or "unknown" for r in firsts)),
        "mean_cost": round(spend / len(batches), 2) if batches else 0.0,
        "median_cost": round(statistics.median(costs), 2) if costs else 0.0,
        "spend": round(spend, 2),
        "fix_rounds": sum(r.get("fix_rounds") or 0 for r in firsts),
        "remaining": sum(len(r.get("remaining") or []) for r in firsts),
        "base": {
            "batches": sum(1 for r in rows if r.get("base_tests")),
            "new": sum(r.get("base_tests") or 0 for r in rows),
            "passing": sum(len(r.get("base_passing") or []) for r in rows),
        },
        "verdicts": dict(Counter(_verdict(batch) for batch in batches)),
        "test_findings": dict(findings),
        "design_findings": design,
    }


def _design(lists: Iterable[list[dict] | None]) -> int:
    return sum(
        1 for found in lists for f in found or [] if f.get("category") == "design"
    )


def _batches(rows: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    """Each batch's records, first record first, and the resumed records whose first is absent.

    A `place resume` unit saves a record of its own for a batch already counted, so it joins
    the last first record of its batch before it; one cut off by `--since` joins none.
    """
    batches: list[list[dict]] = []
    latest: dict[str, list[dict]] = {}
    orphans = []
    for record in rows:
        batch = str(record.get("batch") or "")
        if not record.get("resumed"):
            latest[batch] = [record]
            batches.append(latest[batch])
        elif batch in latest:
            latest[batch].append(record)
        else:
            orphans.append(record)
    return batches, orphans


def _cost(record: dict) -> float:
    return sum((record.get("costs") or {}).values())


def _rung(record: dict) -> str:
    rung = record.get("implementer")
    if isinstance(rung, dict) and rung.get("model") and rung.get("effort"):
        name = f"{rung['model']}-{rung['effort']}"
        version = (record.get("models") or {}).get("implement")
        return f"{name} ({version})" if version else name
    return "unknown"


def _verdict(batch: list[dict]) -> str:
    """The token of the batch's last landing verdict, from its latest record that ran one."""
    line = next((r["verdict"] for r in reversed(batch) if r.get("verdict")), "")
    if not line:
        return "not-run"
    found = VERDICT_LINE.match(line)
    return found.group(1) if found else "none"


def render(m: dict) -> str:
    if not m["batches"]:
        return "no review records"
    base = m["base"]
    return "\n".join(
        [
            f"{m['batches']} batches, mean cost ${m['mean_cost']}",
            f"  outcomes: {_counts(m['outcomes'])}",
            f"  new tests passing without the fix: {base['passing']} of {base['new']} "
            f"in {base['batches']} batches",
            f"  test findings at confidence {CONFIDENCE_FLOOR}+: "
            f"{_counts(m['test_findings'])}",
            f"  design findings: {_acted_on(**m['design_findings'])}",
        ]
    )


def _acted_on(raised: int, acted_on: int) -> str:
    share = f" ({acted_on / raised:.0%})" if raised else ""
    return f"{raised} raised, {acted_on} reached the fix round{share}"


def render_rungs(rungs: dict[str, dict]) -> str:
    """A count line, then one row per rung."""
    if not rungs:
        return "no review records"
    total = sum(m["batches"] for m in rungs.values())
    spend = sum(m["spend"] for m in rungs.values())
    width = max(len(name) for name in rungs)
    lines = [f"{total} batches in {len(rungs)} rungs, spend ${spend:.2f}"]
    for name, m in rungs.items():
        base = m["base"]
        share = f" ({base['passing'] / base['new']:.0%})" if base["new"] else ""
        lines.append(
            f"  {name:<{width}}  {m['batches']} batches, ${m['spend']:.2f} "
            f"(median ${m['median_cost']:.2f}), fix rounds {m['fix_rounds']}, "
            f"remaining {m['remaining']}, passing on base {base['passing']}/{base['new']}"
            f"{share}; outcomes: {_counts(m['outcomes'])}; "
            f"verdicts: {_counts(m['verdicts'])}"
        )
    return "\n".join(lines)


def _counts(counts: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"


def main(argv: Sequence[str] | None = None) -> int:
    p = ArgumentParser(
        prog="fanout.py stats",
        description=(__doc__ or "").partition("\n")[0],
        allow_abbrev=False,
    )
    p.add_argument(
        "--dir",
        action="append",
        type=Path,
        help=f"a state directory of review records (default {STATE_DIR}); repeatable",
    )
    p.add_argument(
        "--since", default="", help="only records saved on or after YYYY-MM-DD"
    )
    p.add_argument(
        "--by-rung",
        action="store_true",
        help="the measures per implementer rung (<model>-<effort>) and model version",
    )
    p.add_argument("--json", action="store_true", help="print the measures as JSON")
    args = p.parse_args(argv)
    rows = load(args.dir or [STATE_DIR], args.since)
    if args.by_rung:
        rungs = by_rung(rows)
        print(json.dumps(rungs) if args.json else render_rungs(rungs))
        return 0
    measures = summarize(rows)
    print(json.dumps(measures) if args.json else render(measures))
    return 0
