"""The fan-out batches that stopped for a person, and the line each agent stopped on.

WHY. A quarter of fan-out batches end `needs-input` or `failed`, and the review record kept only
that outcome. Over 2026-10-25 to 2026-11-08, 17 of the 49 `needs-input` batches gave no reason
any record field showed. `review_record.Record.blocker` keeps the line the agent's report ended
on, and this module lists those lines, so the reasons can be sorted.

The list reads every record in the window, not only those of merged PRs, because most such
batches merged nothing. `pipeline_timeline.py` prints it after its PR rows.
"""

from datetime import datetime
from pathlib import Path


from dev.fanout_lib.batch_state import BatchState
from dev.fanout_lib.record_store import records

STOPPED = (BatchState.NEEDS_INPUT, BatchState.FAILED)
# The blocker line as the summary prints it.
LINE_CHARS = 120


def load_stops(directory: Path, since: datetime) -> list[dict]:
    """Each batch saved on or after `since` that ended `needs-input` or `failed`.

    `blocker` is the line the agent stopped on, "" in a record saved before the field existed.
    """
    return [
        {
            "batch": saved.batch,
            "outcome": saved.record["outcome"],
            "blocker": str(saved.record.get("blocker") or ""),
        }
        for saved in records(directory, since)
        if saved.record.get("outcome") in STOPPED
    ]


def stop_lines(stops: list[dict]) -> list[str]:
    """The stopped batches' count by outcome, then each one's blocker line."""
    if not stops:
        return ["batches stopped for a person: 0"]
    counts = {o: sum(1 for s in stops if s["outcome"] == o) for o in STOPPED}
    silent = sum(1 for s in stops if not s["blocker"])
    lines = [
        f"batches stopped for a person: {len(stops)} ("
        + ", ".join(f"{o} {n}" for o, n in counts.items())
        + f"), {silent} with no blocker line"
    ]
    lines.extend(
        f"  {s['batch']} {s['outcome']}: {s['blocker'][:LINE_CHARS]}"
        for s in stops
        if s["blocker"]
    )
    return lines
