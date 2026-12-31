"""The text view of `place status` and `place runs`: a count line, then what needs attention.

An orchestrator polls `place status` hundreds of times, and a batch that landed or was
cleaned reads the same on every poll. The default view counts those and lists the
rest. `--all` restores one line per batch.
"""

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING


from dev.fanout_lib import operator_hold
from dev.fanout_lib.batch_state import BatchState
from lib.progress import count_line

if TYPE_CHECKING:
    from dev.fanout_lib.manifest import Batch

# Counted, never listed, unless `--all` asks: nothing is left for the orchestrator to do.
SETTLED = frozenset({BatchState.LANDED, BatchState.CLEANED})
# What a long line keeps of a reviewer's question, and of the reason that also holds the PR.
QUESTION_CHARS = 180
ALSO_CHARS = 60


def one_line(text: str, limit: int = 300) -> str:
    """`text` on one line, cut at `limit`, or after a backticked command that `limit` falls in.

    A reviewer's question that starts inside `limit` is shortened instead, so the line still
    shows the other reason that holds the PR and the PR link the text ends on. Such a line can
    pass `limit`.
    """
    # Collapse whitespace before truncating, so a cut mid-line cannot put a newline in a one-line
    # status.
    line = " ".join(text.split())
    lead, asks, rest = line.partition(operator_hold.REVIEW)
    if len(line) <= limit or not asks or len(lead) > limit:
        if line[:limit].count("`") % 2:
            limit = line.find("`", limit) + 1 or limit
        return line[:limit]
    rest, _, link = rest.rpartition(" ")
    question, also, other = rest.partition(operator_hold.ALSO)
    return (
        f"{lead}{asks}{_clip(question, QUESTION_CHARS)}"
        f"{also}{_clip(other, ALSO_CHARS)} {link}"
    )


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit].rstrip()}…"


def _without_final_text(row: dict) -> str:
    """A `done` row's line cut after the PR URL, keeping a trailing `permission_denials=N`."""
    line, url = row["line"], row["pr_url"]
    if not url or url not in line:
        return line
    head, _, tail = line.partition(url)
    denials = [w for w in tail.split()[:1] if w.startswith("permission_denials=")]
    return " ".join([head + url, *denials])


def status_lines(rows: Iterable[dict], show_all: bool) -> list[str]:
    """The count line, then the batches `place status` prints by default.

    Args:
        rows: the rows `status.collect` returned.
        show_all: print every batch's full line.

    Returns:
        The lines to print. A `done` batch shows as its PR URL without the agent's final
        text. Every other unsettled state keeps its full line, which the orchestrator
        acts on. The count line names each batch throttled over its MemoryHigh and each
        batch GitHub could not be asked about.
    """
    rows = list(rows)
    lines = [count_line(r["state"] for r in rows)]
    unconfirmed = [r["batch"] for r in rows if r["pr_unconfirmed"]]
    throttled = [r["batch"] for r in rows if r.get("throttled")]
    if throttled:
        lines[0] += f"; {', '.join(throttled)} throttled over MemoryHigh"
    if unconfirmed:
        lines[0] += (
            f"; GitHub could not be asked for the PR of {', '.join(unconfirmed)}, "
            "read from the final text instead"
        )
    for r in rows:
        if show_all:
            lines.append(r["line"])
        elif r["state"] == BatchState.DONE:
            lines.append(_without_final_text(r))
        elif r["state"] not in SETTLED:
            lines.append(r["line"])
    return lines


def runs_lines(
    runs: list,
    show_all: bool,
    held: Mapping[tuple[str, str], tuple[str, str]] | None = None,
    one_line: Callable[[str], str] = one_line,
) -> list[str]:
    """The count line, then the runs `place runs` prints by default.

    Args:
        runs: the `Manifest`s to show.
        show_all: print every run and every batch, cleaned ones included.
        held: `status.held_batches`' answer for the standing batches.
        one_line: collapses a held batch's reason to one line.

    Returns:
        The lines to print. A run appears with its standing batches only, and a run whose
        batches are all cleaned is counted in the last line instead. A held batch is counted
        under its state, `parked`, `needs-input` or `throttled`, and reads its reason in place
        of `standing`. A batch the worktree sweep stopped on is counted as `sweep-stopped` and
        reads the `kept:` line that stopped it.
    """
    held = held or {}

    def state(b: Batch) -> str:
        if b.removed_at:
            return BatchState.CLEANED
        if (b.host, b.batch) in held:
            return held[(b.host, b.batch)][0]
        return "sweep-stopped" if b.sweep_stopped else "standing"

    lines = [count_line(state(b) for r in runs for b in r.batches)]
    hidden = 0
    for r in runs:
        shown = [b for b in r.batches if show_all or not b.removed_at]
        if not shown and not show_all:
            hidden += 1
            continue
        lines.append(f"{r.run_id}  orchestrator {r.orchestrator_branch}")
        for b in shown:
            when = f"cleaned {b.removed_at}" if b.removed_at else state(b)
            if not b.removed_at and (b.host, b.batch) in held:
                when = one_line(held[(b.host, b.batch)][1])
            elif not b.removed_at and b.sweep_stopped:
                when = f"sweep-stopped: {b.sweep_kept.line}"
            issues = ",".join(f"#{n}" for n in b.issues)
            lines.append(f"  {b.batch} on {b.login}: {b.branch} {issues} {when}")
    if hidden:
        lines.append(f"{hidden} run(s) with no standing batch; --all lists them")
    return lines
