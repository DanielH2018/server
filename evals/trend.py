"""Cross-run trend tracking for the homelab eval cases.

The chezmoi eval engine (`run-evals.mjs --json report.json`) writes an array of
per-case aggregates. This rolls those aggregates into `evals/history.json` across
runs, so a case that was reliably passing and suddenly drops is surfaced as a
REGRESSION, a single miss after a mixed window or other oscillation shows up as
FLAKY, and reliably-passing cases are reported as STABLE.

`--skip-list` prints the cases the next sweep may leave out: those STABLE within the current
epoch, unless the epoch changed since the last run or no full run is recorded in the last four
weeks.

The engine stays the single source of truth — this only consumes its report.json.
Only HERMETIC runs are trended: subscription runs are too noisy to trend
(see evals/README.md), so `--mode subscription` reports current status without
recording or comparing.
"""

import argparse
import json
import os
import time
from pathlib import Path

HISTORY = Path(__file__).parent / "history.json"
CASES = Path(__file__).parent / "cases"
# Run-level records live beside the per-case lists under this key. A case id is always
# `<agent>/<case>`, so a key without a slash never collides with one.
RUNS_KEY = "_runs"
# main's exit code for a report with no healthy trial in any case; eval-run.sh.j2 branches on it.
NO_SIGNAL_RC = 2
SKIPPED = "SKIPPED"
UNKNOWN_EPOCH = "unknown"
# Four weekly sweeps, less a day: a run's ts is stamped when the sweep ends, and sweeps vary in length.
FULL_RUN_EVERY_S = 27 * 86400


def load_history(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return {}


def write_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def record_run(
    history: dict, report: list[dict], ts: int, mode: str, epoch: str = UNKNOWN_EPOCH
) -> dict:
    """Append one entry per case, plus one run entry under RUNS_KEY; returns the updated history.

    The run entry carries the sweep's total cost (`sweep_cost`) and how many cases the engine
    skipped (`skipped`); a run with none skipped is a full run.

    `epoch` tags the worker configuration that produced the run (model + coding-agent version).
    A regression across an epoch boundary is likely the *worker* changing, not the harness — the
    trend summary flags that so an upgrade isn't mistaken for a harness regression.
    """
    for case in report:
        # INCONCLUSIVE runs carry no pass/fail signal — record the status but leave
        # thresholdMet null so the trend math skips them (mirrors the engine).
        met = None if case.get("status") == "INCONCLUSIVE" else case["thresholdMet"]
        history.setdefault(case["id"], []).append(
            {
                "ts": ts,
                "mode": mode,
                "epoch": epoch,
                "status": case["status"],
                "passes": case["passes"],
                "healthy": case["healthy"],
                "passRate": case["passRate"],
                "thresholdMet": met,
            }
        )
    history.setdefault(RUNS_KEY, []).append(
        {
            "ts": ts,
            "mode": mode,
            "epoch": epoch,
            "costUsd": sweep_cost(report),
            "skipped": sum(case.get("status") == SKIPPED for case in report),
        }
    )
    return history


def sweep_cost(report: list[dict]) -> float | None:
    """Total `costUsd` over a report's case entries, or None when any entry lacks it.

    The engine prints the same sum as its `sweep cost:` line, at 4 decimals, so the total is
    rounded to match. The sweep cron concatenates one report per agent, so its total is the sum
    of several `sweep cost:` lines. A report from before the engine priced its calls records
    None rather than 0. So does a report where only some entries carry a cost: a partial sum
    would read as a total while undercounting.
    """
    costs: list[float] = []
    for case in report:
        cost = case.get("costUsd")
        if not isinstance(cost, (int, float)) or isinstance(cost, bool):
            return None
        costs.append(float(cost))
    return round(sum(costs), 4) if costs else None


def no_signal_reasons(report: list[dict]) -> list[str] | None:
    """The distinct infra reasons of a report in which no case that ran has a healthy trial, else None.

    Such a run measured nothing: every trial failed before grading, such as on a rejected API
    key. Recording it would append a row per case that reads like any other run, so `main`
    refuses it instead. An empty report also counts as no signal. A report whose every case
    the engine skipped is not one: it records the skips, so the week stays visible in history.
    """
    ran = [case for case in report if case.get("status") != SKIPPED]
    if report and not ran:
        return None
    if any(case.get("healthy") for case in ran):
        return None
    reasons = {
        run.get("reason") or run.get("status") or "unknown"
        for case in ran
        for run in case.get("_runs", [])
    }
    return sorted(reasons)


def _signal(entries: list[dict], mode: str) -> list[bool]:
    """thresholdMet values for `mode` entries that carry a pass/fail signal, in order."""
    return [
        e["thresholdMet"]
        for e in entries
        if e.get("mode") == mode and e.get("thresholdMet") is not None
    ]


def _epoch_shift(entries: list[dict], mode: str) -> tuple[str, str] | None:
    """Return (prev_epoch, cur_epoch) when the last two signal-bearing `mode` entries differ.

    Returns None when there are fewer than two signal-bearing entries or their epochs
    match. Used to flag a regression that coincides with a worker change (a new model /
    agent version) rather than a harness change.
    """
    signal_entries = [
        e
        for e in entries
        if e.get("mode") == mode and e.get("thresholdMet") is not None
    ]
    if len(signal_entries) < 2:
        return None
    prev, cur = (
        signal_entries[-2].get("epoch", "unknown"),
        signal_entries[-1].get("epoch", "unknown"),
    )
    return (prev, cur) if prev != cur else None


def classify(
    history: dict, *, mode: str = "hermetic", window: int = 5, stable_n: int = 3
) -> dict:
    """Bucket each case by its recent signal history.

    Categories are exclusive; a case needs at least two signal-bearing runs to be classified.

    A miss is `regressed` only when the trend can attribute it: the case was stable before this
    run (met threshold in each of the `stable_n` runs before it), or it missed in the previous run
    too. At k=3 trials and a 2/3 threshold one unlucky trial is a miss, so a single miss after a
    mixed window is `flaky`, not a regression (#5796). Only `regressed` pages.
    """
    out: dict[str, list[str]] = {
        "regressed": [],
        "recovered": [],
        "flaky": [],
        "stable": [],
    }
    for cid in sorted(history):
        if cid == RUNS_KEY:
            continue
        sig = _signal(history[cid], mode)
        if len(sig) < 2:
            continue
        cur, prev, recent = sig[-1], sig[-2], sig[-window:]
        before = sig[-stable_n - 1 : -1]
        was_stable = len(before) == stable_n and all(before)
        if not cur and (was_stable or not prev):
            out["regressed"].append(cid)
        elif cur and not prev:
            out["recovered"].append(cid)
        elif len(sig) >= stable_n and all(sig[-stable_n:]):
            out["stable"].append(cid)
        elif True in recent and False in recent:
            out["flaky"].append(cid)
    return out


def skip_list(
    history: dict,
    *,
    epoch: str,
    now: int,
    case_ids: set[str],
    mode: str = "hermetic",
    stable_n: int = 3,
) -> list[str]:
    """The case ids the next `mode` sweep may skip, sorted; empty when it must run every case.

    The sweep runs every case when no run is recorded, when `epoch` is unknown or differs from
    the last run's, or when no full run (one that skipped nothing) is recorded within
    FULL_RUN_EVERY_S of `now`. Otherwise a case is skippable when its last `stable_n` signal
    entries in `epoch` all met threshold, the latest run recorded it, and `case_ids` (the case
    files on disk) still holds it. The engine refuses a skip list naming an unknown case.
    """
    runs = [r for r in history.get(RUNS_KEY, []) if r.get("mode") == mode]
    if not runs or epoch == UNKNOWN_EPOCH or runs[-1].get("epoch") != epoch:
        return []
    last_full = max((r["ts"] for r in runs if not r.get("skipped")), default=None)
    if last_full is None or now - last_full >= FULL_RUN_EVERY_S:
        return []
    latest_ts = runs[-1]["ts"]
    in_epoch = {
        cid: [e for e in entries if e.get("epoch") == epoch]
        for cid, entries in history.items()
        if cid != RUNS_KEY
        and cid in case_ids
        and any(e.get("ts") == latest_ts for e in entries)
    }
    return classify(in_epoch, mode=mode, stable_n=stable_n)["stable"]


def case_ids_on_disk(cases: Path) -> set[str]:
    """The `id` of every case file under `cases/<agent>/*.json`."""
    return {json.loads(p.read_text())["id"] for p in cases.glob("*/*.json")}


def _rate(history: dict, cid: str, mode: str) -> str:
    latest = next(
        (
            e
            for e in reversed(history[cid])
            if e.get("mode") == mode and e.get("thresholdMet") is not None
        ),
        None,
    )
    return f"{latest['passes']}/{latest['healthy']}" if latest else "?"


def _print_summary(history: dict, buckets: dict, mode: str, recorded: bool) -> None:
    # eval-run.sh.j2 builds the PR body from the LAST 800 bytes of this output, so the long
    # STABLE list goes first and the cases a reader acts on go last, REGRESSED nearest the end.
    stable = buckets["stable"]
    if stable:
        print(f"  STABLE({len(stable)})  {', '.join(stable)}")
    for cid in buckets["recovered"]:
        print(f"  RECOVERED  {cid}  (now {_rate(history, cid, mode)})")
    for cid in buckets["flaky"]:
        print(f"  FLAKY      {cid}  (now {_rate(history, cid, mode)})")
    for cid in buckets["regressed"]:
        shift = _epoch_shift(history[cid], mode)
        note = (
            f"  [worker epoch {shift[0]} -> {shift[1]}: may be the worker, not the harness]"
            if shift
            else ""
        )
        print(f"  REGRESSED  {cid}  (now {_rate(history, cid, mode)}){note}")
    if not any(buckets.values()):
        print("  no cross-run deltas")
    print(f"\nhistory {'updated' if recorded else 'NOT written'} ({mode} run).")


def main(argv: list[str] | None = None, now: int | None = None) -> int:
    """Roll a report.json into evals/history.json and print the cross-run trend summary.

    In `--mode subscription`, reports current FAILs without recording or comparing. In
    `--mode hermetic` (default), records the run, classifies each case as REGRESSION /
    FLAKY / STABLE, prints the summary, and writes history back unless `--no-write` is
    passed. Returns 1 if any case regressed, else 0. A report with no healthy trial in any
    case is not recorded: it prints the infra reasons and returns NO_SIGNAL_RC.

    `--skip-list` takes no report: it prints `skip_list`'s ids, one per line, the format the
    engine's `--skip-file` reads, and returns 0.
    """
    p = argparse.ArgumentParser(
        description="Roll eval report.json into cross-run trends."
    )
    p.add_argument(
        "report", type=Path, nargs="?", help="report.json from run-evals.mjs --json"
    )
    p.add_argument(
        "--skip-list",
        action="store_true",
        help="print the case ids the next sweep may skip, one per line, and exit",
    )
    p.add_argument("--cases", type=Path, default=CASES, help=argparse.SUPPRESS)
    p.add_argument("--history", type=Path, default=HISTORY)
    p.add_argument("--mode", choices=["hermetic", "subscription"], default="hermetic")
    p.add_argument("--window", type=int, default=5)
    p.add_argument("--stable-n", type=int, default=3)
    p.add_argument(
        "--epoch",
        default=os.environ.get("CLAUDE_EVAL_EPOCH", "unknown"),
        help="worker-epoch tag (e.g. 'opus-4.8/cc-2.0') recorded with each entry; a regression "
        "across an epoch boundary is flagged as possibly the worker, not the harness",
    )
    p.add_argument(
        "--no-write", action="store_true", help="report only; don't update history"
    )
    args = p.parse_args(argv)
    if args.skip_list == (args.report is not None):
        p.error("pass either a report or --skip-list")

    if args.skip_list:
        ids = skip_list(
            load_history(args.history),
            epoch=args.epoch,
            now=int(time.time()) if now is None else now,
            case_ids=case_ids_on_disk(args.cases),
            mode=args.mode,
            stable_n=args.stable_n,
        )
        print("\n".join(ids))
        return 0

    report = json.loads(args.report.read_text())
    if args.mode != "hermetic":
        failing = [c["id"] for c in report if c.get("status") == "FAIL"]
        print(
            "subscription run — trends require hermetic (API-key) runs; not recorded."
        )
        print(f"  current FAILs: {', '.join(failing) if failing else 'none'}")
        return 0

    reasons = no_signal_reasons(report)
    if reasons is not None:
        print(
            "no healthy trial in any case: the run measured nothing; history NOT written."
        )
        print(f"  infra reasons: {'; '.join(reasons) or 'none reported'}")
        return NO_SIGNAL_RC

    history = record_run(
        load_history(args.history), report, int(time.time()), args.mode, args.epoch
    )
    buckets = classify(
        history, mode=args.mode, window=args.window, stable_n=args.stable_n
    )
    recorded = not args.no_write
    _print_summary(history, buckets, args.mode, recorded)
    if recorded:
        write_json(args.history, history)
    return 1 if buckets["regressed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
