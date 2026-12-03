"""One row for each open change: its stage, its state within the stage, and since when.

A change is keyed by its PR, or by its fan-out batch before the batch has a PR. Each stage has
an owner, and the row's state is that owner's own word:

- implementation and review: the batch's running phase, which the fan-out pipeline writes to
  `.fanout/phase` and `fanout.py board` reads;
- waiting to land: the PR's draft flag and CI, from the PR list the page caches;
- landing and deploying: the landing's state from `land.sh --status`, split at the merge;
- ended: the landing's verdict, with the `next` action from its `LAND-RESULT:` line, or the
  batch's own state when it stopped without a PR.

This module is the one mapping from those sources to a stage. `land.sh --status` names the
landing states, which are after the merge, and the words for each `next` action. The daemon
cannot import fanout_lib, so the review phase below is a copy; the deploy UI's CLAUDE.md,
*Changes*, names the test that holds it.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ci_verdict import CIVerdict

from deploy_ui_lib import deploy_ui_states as states
from deploy_ui_lib.deploy_ui_reads import PrRow


class Stage(StrEnum):
    IMPLEMENTATION = "implementation"
    REVIEW = "review"
    WAITING = "waiting to land"
    LANDING = "landing"
    DEPLOYING = "deploying"
    ENDED = "ended"


_STAGE_RANK = {s: n for n, s in enumerate(Stage)}

# What `review/batch_run.py` writes to `.fanout/phase` while a reviewer session runs.
REVIEW_PHASE = "review"

# A batch that stopped this long ago with no open PR and no landing is not shown.
WINDOW_S = 24 * 3600
# A merged change whose landing needs nothing more, or whose next action this host cannot
# read, shows its verdict this long; a verdict that needs an action shows for `WINDOW_S`.
FINISHED_S = 3600


@dataclass(frozen=True)
class BatchRow:
    """One fan-out batch, as one row of `fanout.py board`.

    Attributes:
        running: whether its unit is active; None when its host's read timed out.
        phase: the pipeline phase `.fanout/phase` names, or "".
        phase_since: the epoch second that phase began, or None.
        ended_at: the epoch second its report was last written, or None.
        next: the `next` field of the newest `LAND-RESULT:` line in its worktree, or "".
    """

    batch: str
    host: str
    branch: str
    state: str
    running: bool | None
    phase: str
    phase_since: float | None
    launched_at: float | None
    ended_at: float | None
    pr: str
    next: str

    @classmethod
    def parse(cls, raw: dict) -> "BatchRow":
        """The row from one parsed board object.

        Raises:
            KeyError, TypeError, ValueError: the object is not a board row.
        """
        url = str(raw.get("pr_url") or "")
        return cls(
            batch=str(raw["batch"]),
            host=str(raw["host"]),
            branch=str(raw["branch"]),
            state=str(raw["state"]),
            running=None if raw["running"] is None else bool(raw["running"]),
            phase=str(raw.get("phase") or ""),
            phase_since=_epoch(raw.get("phase_since")),
            launched_at=_epoch(raw.get("launched_at")),
            ended_at=_epoch(raw.get("ended_at")),
            pr=url.rstrip("/").rsplit("/", 1)[-1] if "/pull/" in url else "",
            next=str(raw.get("next") or ""),
        )

    def last_seen(self) -> float | None:
        return self.ended_at or self.phase_since or self.launched_at


def _epoch(value: str | float | None) -> float | None:
    return None if value in (None, "") else float(value)


@dataclass(frozen=True)
class Place:
    """Where a change stands: its stage, the owner's word for its state, and what it waits on.

    Attributes:
        label: the state as the page shows it.
        since: the epoch second the change entered `state`, or None when no source says.
        next: the `next` action of the landing that ended it, or "".
        tone: the tone `land.sh --status` gives an ended landing's verdict, or "".
        needs_action: whether the change stands still until someone acts on it.
        finished: whether its landing ended and needs nothing more.
    """

    stage: Stage
    state: str
    label: str
    since: float | None
    waits_on: str
    next: str = ""
    tone: str = ""
    needs_action: bool = False
    finished: bool = False


@dataclass(frozen=True)
class BatchCell:
    """The batch column; `state` is "" while its host's read is unavailable."""

    id: str
    host: str
    state: str


@dataclass(frozen=True)
class ChangeRow:
    """One change, as `/api/changes` serializes it."""

    key: str
    pr: str
    title: str
    branch: str
    stage: str
    state: str
    label: str
    since: float | None
    in_state_s: int | None
    waits_on: str
    next: str
    tone: str
    needs_action: bool
    finished: bool
    batch: BatchCell | None


def _change(
    key: str,
    pr: str,
    title: str,
    branch: str,
    place: Place,
    b: BatchRow | None,
    now: float,
) -> ChangeRow:
    since = place.since
    return ChangeRow(
        key=key,
        pr=pr,
        title=title,
        branch=branch,
        stage=str(place.stage),
        state=place.state,
        label=place.label,
        since=since,
        in_state_s=None if since is None else max(0, int(now - since)),
        waits_on=place.waits_on,
        next=place.next,
        tone=place.tone,
        needs_action=place.needs_action,
        finished=place.finished,
        batch=None
        if b is None
        else BatchCell(b.batch, b.host, "" if b.running is None else b.state),
    )


def _landing_place(landing: states.Landing) -> Place:
    """A live landing's place."""
    state, progress = landing.state, landing.progress
    if landing.alive is False:
        waits = "nothing: its landing process is gone; re-run land.sh"
    elif landing.queue == "waiting":
        waits = f"the turn, place {landing.position} in the queue"
    elif landing.queue == "stepped-out" and landing.reason:
        waits = f"the turn, which it gave back {landing.reason}"
    elif landing.queue == "stepped-out":
        waits = "the turn, which it stepped out of"
    elif progress:
        waits = f"{progress.done}/{progress.total} {progress.what}"
    else:
        waits = f"its {landing.label} step"
    stage = Stage.DEPLOYING if landing.merged else Stage.LANDING
    return Place(
        stage,
        state,
        landing.label,
        landing.since,
        waits,
        needs_action=landing.alive is not True,
    )


# A PR's state on GitHub once it has left the open list, as `gh pr view --json state` names it.
CLOSED, MERGED = "CLOSED", "MERGED"
# The `next` action of a landing whose promotion was held or whose master CI was red: the one
# open action a later promotion settles. A copy of `outcome.Next.WAIT_LANDING_CLEAR`, which
# the daemon cannot import.
PROMOTION_WAIT = "wait:landing-clear"


def _ended_place(
    record: states.Ended,
    action: states.NextAction | None,
    next_action: str,
    tone: str,
    left_as: str,
    promoted_before: float | None,
) -> Place:
    """An ended landing's place.

    It needs an action when its `next` action is not a finished one. With no `next` this
    host can read, a verdict whose tone is bad needs one. Two things end that. A PR closed
    without merging is out of reach of a fix or a re-run. A merged PR whose one open action
    was the promotion needs nothing once `prod` holds every master commit that was green
    when its landing ended, its own merge commit among them. Any other
    verdict of a merged PR keeps its flag: a promotion does not make an unhealthy workload
    healthy, apply a secret by hand or build a host package.

    Args:
        left_as: `CLOSED` or `MERGED` once the PR has left the open list, else "".
        promoted_before: the epoch second before which every master commit that went green
            is in `prod`, or None when no reading says.
    """
    waits = (action.label if action else next_action) or (
        "its LAND-RESULT line, which this host cannot read"
    )
    verdict = record.verdict
    unfinished = not (action and action.finished) if next_action else tone == "bad"
    promoted = promoted_before is not None and record.since < promoted_before
    if unfinished and left_as == CLOSED:
        unfinished, waits = False, "nothing: the PR was closed without merging"
    elif (
        unfinished and left_as == MERGED and promoted and next_action == PROMOTION_WAIT
    ):
        unfinished, waits = False, "nothing: a later promotion deployed its commit"
    return Place(
        Stage.ENDED,
        verdict,
        verdict,
        record.since,
        waits,
        next_action,
        tone,
        unfinished,
        not unfinished,
    )


def _batch_place(b: BatchRow) -> Place:
    if b.running:
        stage = Stage.REVIEW if b.phase == REVIEW_PHASE else Stage.IMPLEMENTATION
        # A `--no-review` batch runs one session and writes no phase.
        state = b.phase or b.state
        since = b.phase_since or b.launched_at
        return Place(stage, state, state, since, f"its {state} session")
    waits = "its orchestrator, which reads the batch's final message"
    return Place(Stage.ENDED, b.state, b.state, b.ended_at, waits)


def _waiting_place(pr: PrRow, batch: BatchRow | None) -> Place:
    """An open PR's place."""
    ready = "draft" if pr.draft else "ready"
    if pr.ci == CIVerdict.FAIL:
        waits = "a fix for its red CI"
    elif pr.draft:
        waits = "a land.sh run; a draft's CI runs at its turn"
    elif pr.ci == CIVerdict.PENDING:
        waits = "its CI"
    else:
        waits = "a land.sh run"
    since = batch.ended_at if batch and batch.ended_at else pr.created
    return Place(
        Stage.WAITING,
        ready,
        f"{ready}, CI {pr.ci}",
        since,
        waits,
        needs_action=pr.ci == CIVerdict.FAIL,
    )


def change_rows(
    prs: Sequence[PrRow] | None,
    status: states.Status,
    batches: Sequence[BatchRow] | None,
    branch_prs: Mapping[str, str],
    results: Mapping[str, str],
    titles: Mapping[str, str],
    now: float,
    left: Mapping[str, str],
    promoted_before: float | None,
) -> list[ChangeRow]:
    """One row per open change, ordered by stage, then by how long it has been in its state.

    Args:
        prs: the cached open PR list, or None when it could not be read.
        status: the `land.sh --status` read: the live landings, each landing that named its
            verdict within the records' window, and the words for each `next` action.
        batches: the fan-out batches, or None when no host's board could be read.
        branch_prs: each branch the daemon has seen an open PR for, to that PR's number, so
            a batch keeps its PR after the merge drops the PR from the list.
        results: each PR's `next` action from the newest `LAND-RESULT:` line this host
            can read.
        titles: PR titles already fetched, for a PR the open list no longer holds.
        now: the epoch second the rows are measured at.
        left: each PR known to have left the open list for good, to `CLOSED` or `MERGED`.
        promoted_before: the epoch second before which every master commit that went green
            is in `prod`, or None when no reading says.

    Returns:
        A change's newest source decides its stage: a live landing beats a running batch,
        which beats a verdict older than its phase.
    """
    open_prs = {str(p.number): p for p in prs or ()}
    live = {r.pr: r for r in status.landings}
    verdicts = {r.pr: r for r in status.ended}
    by_pr: dict[str, BatchRow] = {}
    lone: list[BatchRow] = []
    for b in batches or ():
        pr = branch_prs.get(b.branch) or b.pr
        if pr:
            by_pr[pr] = b
        else:
            lone.append(b)

    rows = []
    for pr in sorted({*open_prs, *live, *verdicts, *by_pr}, key=int):
        b, verdict = by_pr.get(pr), verdicts.get(pr)
        if pr in live:
            place = _landing_place(live[pr])
        elif b and b.running and not (verdict and verdict.since > (b.phase_since or 0)):
            place = _batch_place(b)
        elif verdict:
            next_action = b.next if b and b.next else results.get(pr, "")
            action = status.next_actions.get(next_action)
            tone = status.hint(verdict.verdict)[0]
            left_as = "" if prs is None or pr in open_prs else left.get(pr, "")
            place = _ended_place(
                verdict, action, next_action, tone, left_as, promoted_before
            )
            aged = now - verdict.since > FINISHED_S
            if place.finished and pr not in open_prs and aged:
                continue
        elif pr in open_prs:
            place = _waiting_place(open_prs[pr], b)
        elif b and b.running is not None and _recent(b, now):
            place = _batch_place(b)
        else:
            continue
        listed = open_prs.get(pr)
        title = (listed.title if listed else "") or titles.get(pr, "")
        branch = listed.branch if listed else b.branch if b else ""
        rows.append(_change(f"pr:{pr}", pr, title, branch, place, b, now))
    for b in lone:
        # A batch whose host did not answer has no stage to show until it does.
        if b.running is not None and _recent(b, now):
            key = f"batch:{b.host}:{b.batch}"
            rows.append(_change(key, "", "", b.branch, _batch_place(b), b, now))
    rows.sort(key=lambda r: (_STAGE_RANK[Stage(r.stage)], r.since or now))
    return rows


def _recent(b: BatchRow, now: float) -> bool:
    seen = b.last_seen()
    return bool(b.running) or (seen is not None and now - seen <= WINDOW_S)
