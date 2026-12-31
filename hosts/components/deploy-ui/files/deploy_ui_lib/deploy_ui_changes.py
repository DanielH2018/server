"""One row for each open change: its stage, its state within the stage, and since when.

A change is keyed by its PR, or by its fan-out batch before the batch has a PR. Each stage has
an owner, and the row's state is that owner's own word:

- implementation and review: the batch's running phase, which the fan-out pipeline writes to
  `.fanout/phase` and `fanout.py board` reads;
- waiting to land: the PR's draft flag and CI, from the PR list the page caches;
- landing and deploying: the landing's state from `land.sh --status`, split at the merge;
- ended: the landing's verdict, with the `next` action its state record names, or the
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
from deploy_ui_lib.deploy_ui_gates import Prod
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
# The state a running batch the board names throttled reads as.
THROTTLED = "throttled"

# A batch that stopped this long ago with no open PR and no landing is not shown.
WINDOW_S = 24 * 3600
# A merged change whose landing needs nothing more shows its verdict this long; a verdict
# that needs an action shows for `WINDOW_S`.
FINISHED_S = 3600


@dataclass(frozen=True)
class BatchRow:
    """One fan-out batch, as one row of `fanout.py board`.

    Attributes:
        running: whether its unit is active; None when its host's read timed out.
        phase: the pipeline phase `.fanout/phase` names, or "".
        phase_since: the epoch second that phase began, or None.
        ended_at: the epoch second its report was last written, or None.
        throttled: why its running unit is stalled over its MemoryHigh, in the board's
            words, or "". A board without the key reads as not throttled.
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
    throttled: str = ""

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
            throttled=str(raw.get("throttled") or ""),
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
        dismiss: the key of the landing the operator can dismiss or restore, or "" for a row
            whose open action is not an apply by hand.
        dismissed_at: the epoch second the operator dismissed it, or None.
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
    dismiss: str = ""
    dismissed_at: float | None = None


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
    dismiss: str
    dismissed_at: float | None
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
        dismiss=place.dismiss,
        dismissed_at=place.dismissed_at,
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


def _ended_place(
    record: states.Ended,
    status: states.Status,
    left_as: str,
    prod: Prod,
    dismissed: Mapping[str, float],
) -> Place:
    """An ended landing's place.

    It needs an action when its record's `next` action is not a finished one. A record that
    names no `next` needs one when its verdict's tone is bad. A PR closed without merging is
    out of reach of a fix or a re-run, so its row needs nothing. A merged PR's row needs
    nothing once a later deploy settled its landing, as `_settled_later` rules.

    A row whose open action is an apply by hand can be dismissed, because no read sees the
    apply. A dismissed row needs nothing, and is not finished, so it stays on the table with
    the time it was dismissed.

    Args:
        status: the `land.sh --status` read the record came from.
        left_as: `CLOSED` or `MERGED` once the PR has left the open list, else "".
        prod: which green master commits `prod` holds.
        dismissed: each dismissed landing's key, to when it was dismissed.
    """
    action = status.next_actions.get(record.next)
    tone = status.hint(record.verdict)[0]
    waits = (action.label if action else record.next) or (
        "the step its verdict names; its record names no next action"
    )
    unfinished = not (action and action.finished) if record.next else tone == "bad"
    settled = _settled_later(record, status, prod) if left_as == MERGED else ""
    if unfinished and left_as == CLOSED:
        unfinished, waits = False, "nothing: the PR was closed without merging"
    elif unfinished and settled:
        unfinished, waits = False, settled
    dismiss = record.landing if unfinished and action and action.by_hand else ""
    dismissed_at = dismissed.get(dismiss) if dismiss else None
    if dismissed_at is not None:
        unfinished, waits = False, "nothing: the operator applied it by hand"
    verdict = record.verdict
    return Place(
        Stage.ENDED,
        verdict,
        verdict,
        record.since,
        waits,
        record.next,
        tone,
        unfinished,
        not unfinished and dismissed_at is None,
        dismiss,
        dismissed_at,
    )


def _settled_later(record: states.Ended, status: states.Status, prod: Prod) -> str:
    """What settled a merged PR's landing after it ended, or "" while nothing has.

    - A landing whose one open action was the promotion of its green merge commit is
      settled once `prod` holds every master commit that was green when it ended.
    - A landing that waits on master CI or the hold to clear is settled once `prod` holds a
      green commit pushed after its merge, which contains its merge commit.
    - A landing whose soak failed is settled once `last-good`, which a passing soak moves,
      names a commit pushed after its merge, and no hold stands. `prod` alone settles
      nothing here: it holds the merge commit from the moment the soak fails.
    - A landing regraded by a later one is settled once a later landing that gated each tag
      it found unhealthy, or every one of its tags when its record names none, ended with the
      verdict that regrades it.

    A promotion settles nothing else: it does not make an unhealthy workload healthy, apply
    a secret by hand or build a host package.
    """
    since, action = record.since, status.next_actions.get(record.next)
    if record.cause in status.promotion_causes and prod.holds_green_before(since):
        return "nothing: a later promotion deployed its commit"
    merged_at = record.merged_at
    pushed_later = merged_at is not None and prod.holds_green_pushed_after(merged_at)
    if action and action.promotion and pushed_later:
        return "nothing: a later promotion deployed a green commit pushed after it"
    soaked = merged_at is not None and prod.soaked_past(merged_at)
    if record.cause in status.soak_causes and soaked:
        return "nothing: a later promotion's soak passed on a commit pushed after it"
    passed = status.regraded_by.get(record.verdict)
    regrade = record.failed or record.tags
    if passed and regrade:
        for r in status.ended:
            if r.verdict == passed and r.since > since and regrade <= r.tags:
                return f"nothing: PR #{r.pr}'s landing of the same tags ended {passed}"
    return ""


def _batch_place(b: BatchRow) -> Place:
    if b.running:
        stage = Stage.REVIEW if b.phase == REVIEW_PHASE else Stage.IMPLEMENTATION
        # A batch that has started no phase has none to show.
        state = b.phase or b.state
        since = b.phase_since or b.launched_at
        if b.throttled:
            return Place(
                stage, THROTTLED, THROTTLED, since, b.throttled, needs_action=True
            )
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
    titles: Mapping[str, str],
    now: float,
    left: Mapping[str, str],
    prod: Prod,
    dismissed: Mapping[str, float],
) -> list[ChangeRow]:
    """One row per open change, ordered by stage, then by how long it has been in its state.

    Args:
        prs: the cached open PR list, or None when it could not be read.
        status: the `land.sh --status` read: the live landings, each landing that named its
            verdict within the records' window, and the words for each `next` action.
        batches: the fan-out batches, or None when no host's board could be read.
        branch_prs: each branch the daemon has seen an open PR for, to that PR's number, so
            a batch keeps its PR after the merge drops the PR from the list.
        titles: PR titles already fetched, for a PR the open list no longer holds.
        now: the epoch second the rows are measured at.
        left: each PR known to have left the open list for good, to `CLOSED` or `MERGED`.
        prod: which green master commits `prod` holds.
        dismissed: each landing the operator dismissed, by its key, to when.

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
            left_as = "" if prs is None or pr in open_prs else left.get(pr, "")
            place = _ended_place(verdict, status, left_as, prod, dismissed)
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
