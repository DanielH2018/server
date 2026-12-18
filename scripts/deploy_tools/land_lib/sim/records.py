"""The landings of a window, as their transition records hold them, for the replay simulator.

`transitions.py` writes one `event=land_transition` line at each state change, and syslog
carries it from both hosts into Loki. `landings` reads those lines back into one `Landing`
for each landing, each holding the asks for the landing turn it made. `sim/simulator.py`
replays the asks through `queue_machine.schedule`.

What the replay takes as given, because no policy of the queue changes it:

- when each landing first asked for the turn, its ticket;
- how long it held the turn each time, from Holding to the state it left the turn for, or
  to its merge for a PR it merged;
- whether it asked with a draft's head, which makes it stackable, as its line into Queued
  names it;
- how long it stayed out of the turn between two asks (Yielded, Rejoining);
- each own CI run outside the turn (OwnRun), at its recorded time;
- how long a holder whose batch's run went red tested before it went on alone (Split);
- how long one of its polls for the turn took (`Landing.poll_s`): its time in the line over
  the polls its Landings ledger line counts;
- how long it ran from its merge to its verdict, or for a serial landing to the line that
  says it gave the serial lock up after the verdict (`transitions.SERIAL_RELEASED`). A serial
  landing whose record holds no such line gives the lock up `UNLOGGED_RELEASE_S` past its
  verdict;
- when a `DEPLOY_HOLD` barred the PRs of the kinds it bars (`holds`).

A holder that merged its PR keeps the turn through Merged, where it merges the members of the
batch it stacked. That time depends on the batch, which a policy changes, so an ask carries
it apart from its hold (`Ask.merging_members`).

A landing that hands off (HandedOff) goes on in a land.sh process from a fresh checkout, which
starts within `HANDOFF_S` of the hand-off: from Armed, holding the turn it was handed
(`turn.HandOver`) or with none (`fresh.LandFresh`), or from Resolving to grade the merged PR
(`fresh.GradeFresh`). `landings` reads the processes of one chain of hand-offs as one landing:
the continuation's first state stands for the state its parent handed off from.

Each ask carries the `drain` its line out of the turn names: the part of its hold the landing
waited live for the verdicts of the landings past their merge, so the replay can serve that
wait itself. A line with no `drain` reads as 0. Each ask that ran CI in the turn carries
whether its line into Testing says the holder published the commit that run tests (`tip`),
which the `next` grant stacks on. A line written before the lines named it reads as
published.

Each landing also carries the `turn_wait` its Landings ledger line (`ledger.py`) recorded,
which a replay is held to. Only the last process of a chain of hand-offs writes that line, and
it counts the waits of every process before it. The ledger line names no state, so it is
matched to the landing of its host and PR whose Verdict transition it follows within
`LEDGER_S`. For a landing whose transition lines were written before they named a drain, the
ask that merged the PR carries the ledger line's `drain_wait` instead, which sums the drain of
every ask.

An ask whose wait reached `merge_timeout` moves into NoTurn and goes on without the turn. It
ends at its merge, or at its move out of the merge wait, and carries the seconds from NoTurn
to that end (`Ask.without_turn`); it never held the turn.

A landing's `Kind` is the one its last line into Queued names. A line written before the
lines named one reads as `Kind.OTHER`, which every rule of the queue lets stack and merge.
An ask carried a draft's head when its line into Queued says `draft=true`. A line
written before the lines named it reads the ask as a draft when it ran a CI run in the turn
(Testing), which counts a ready PR whose untested head ran there too.

A landing that started before the window is context (`Landing.context`). The replay serves its
holds of the turn, its serial lock and its span past its merge, which can bar the window's
first landings, and counts none of its own figures.
"""

import itertools
import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime

from deploy_tools.land_lib import ledger
from deploy_tools.land_lib.core.landing_state import IN_TURN, State
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Kind,
    Place,
    QueueState,
    Rule,
    SerialLock,
)
from deploy_tools.land_lib.outcome import Verdict
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.transitions import EVENT, HOLD_READ, SERIAL_RELEASED

from lib import host_modules
from host_lib import parse_logfmt
from lib.exit_codes import LAND_GAVE_UP

# A syslog line under the writers' tag: from journald's short-unix output (`<epoch> <host>
# landing-annotation[pid]: …`), or from Loki (`<ISO time> <host> landing-annotation: …`).
_LINE = re.compile(
    r"^(?P<ts>\S+) (?P<host>\S+) landing-annotation(?:\[\d+\])?: (?P<msg>.*)$"
)
# How long after a landing's Verdict transition its ledger line may be logged.
LEDGER_S = 5.0
# How long after a HandedOff transition its continuation may start; the record shows 1-3 s.
HANDOFF_S = 60.0
# How long after a serial landing's verdict its release line may be logged. A landing whose
# grading moved to a fresh checkout gives the lock up once that checkout's landing has ended.
RELEASE_S = 60.0
# DECIDED: 0.5 s, when a serial landing whose record holds no release line gave the serial
# lock up past its verdict. On 2026-12-10, PR 11746's lock was still held 0.208 s past its
# verdict, and PR 11641's was free 0.642 s past its own.
UNLOGGED_RELEASE_S = 0.5
# DECIDED: 20, the fewest polls a landing's spacing is fitted from. The stand that ends a wait
# takes the turn or starts a `next` run, so a short wait reads 2-9 s of work a stand where
# waits of 20 polls or more read 1.6 s or less (2026-12-10), and a spacing fitted from it
# would stretch the replay's `merge_timeout` by its 184 polls.
FIT_POLLS = 20
# The states of one wait for the turn: Ahead is that wait under the `next` grant.
_WAITING = frozenset({State.QUEUED, State.AHEAD})


@dataclass(frozen=True)
class Transition:
    """One state change of one landing, as its record names it."""

    host: str
    pr: str
    before: str
    after: str
    at: float
    kind: Kind | None = None
    draft: bool | None = None
    drain: int = 0
    tip: bool | None = None
    verdict: str = ""


@dataclass(frozen=True)
class Ask:
    """One wait for the landing turn and what the landing did with the turn after it.

    Attributes:
        asked: When the landing entered Queued, in epoch seconds.
        queued: The seconds it stood in Queued and Ahead.
        gap: The seconds from the end of the ask before it to this one; 0 for the first.
        held: The seconds it held the turn, or None when it never took it.
        draft: Whether it stood with a draft a holder could stack: its line into Queued
            says so, it ran the draft's CI ahead of the turn (Ahead), or a holder merged
            it.
        merged: Whether the ask ended with the PR merged, by this landing or by a holder.
        yielded: Whether the landing gave the turn back from it into Yielded.
        lead: The seconds from taking the turn to the start of its CI run in the turn.
        testing: The seconds that run took, in Testing; 0 when it ran none.
        merging_members: The seconds it kept the turn in Merged after its own merge, while
            it merged the members of its batch.
        drain_wait: The seconds of `held` it waited for the verdicts of the landings past
            their merge, as its line out of the turn names them, at most `held`.
        tip: Whether the holder published the commit its first CI run in the turn tested,
            for the `next` grant to stack on; True for an ask that ran none.
        without_turn: The seconds from its move into NoTurn, when its wait reached
            `merge_timeout`, to its merge or its move out of the merge wait; None when it
            did not go on without the turn.
        split: The seconds from its move into Testing to its move out of Split, when its
            batch's run was red and it went on alone; None when its batch never split.
        red: Whether it ended the landing with its own PR's run red (`pr-ci-red`), which
            sends the members of a batch it split back to the line as drafts.
    """

    asked: float
    queued: float
    gap: float = 0.0
    held: float | None = None
    draft: bool = False
    merged: bool = False
    lead: float = 0.0
    testing: float = 0.0
    yielded: bool = False
    merging_members: float = 0.0
    drain_wait: float = 0.0
    tip: bool = True
    without_turn: float | None = None
    split: float | None = None
    red: bool = False

    @property
    def past_wait(self) -> float | None:
        """The seconds it lasted past its wait: its hold, or its time without the turn."""
        return self.held if self.held is not None else self.without_turn

    @property
    def tested(self) -> float:
        """When it moved into Testing, in epoch seconds, for an ask that ran CI in the turn."""
        return self.asked + self.queued + self.lead


@dataclass(frozen=True)
class Landing:
    """One landing: its PR, its host, its asks in order and its own CI runs.

    A landing is one land.sh process and every process that continues it after a hand-off.

    Attributes:
        own_runs: Each OwnRun's start and end, in epoch seconds.
        kind: What its PR changes, as its last line into Queued names it.
        past_merge: When its PR merged and when it reached its verdict, in epoch seconds, or
            None when the record shows either not. For a serial landing it ends when the
            landing gave the serial lock up, which it holds through the span.
        context: Whether it started before the window, so it only bars the window's landings.
    """

    host: str
    pr: str
    asks: tuple[Ask, ...]
    own_runs: tuple[tuple[float, float], ...] = field(default=())
    ledger_wait: int | None = None
    kind: Kind = Kind.OTHER
    past_merge: tuple[float, float] | None = None
    context: bool = False

    @property
    def poll_s(self) -> float:
        """The seconds one of its polls for the turn took: `MERGE_POLL_S` and a stand's work.

        `turn._wait` sleeps `MERGE_POLL_S` between two stands and counts each sleep into the
        ledger's `turn_wait`, so a stand that reads the jobs API for the `next` grant makes
        the poll longer by the reads. Each ask stands once more than it sleeps, at the poll
        that ends it, so the work is its time in the line past the sleeps over every stand.
        A landing whose ledger counts fewer than `FIT_POLLS` polls takes `MERGE_POLL_S`.
        """
        polls = (self.ledger_wait or 0) // MERGE_POLL_S
        if polls < FIT_POLLS:
            return MERGE_POLL_S
        past_sleeps = sum(a.queued for a in self.asks) - polls * MERGE_POLL_S
        return MERGE_POLL_S + max(0.0, past_sleeps / (polls + len(self.asks)))


@dataclass(frozen=True)
class Ledgered:
    """One landing's ledger line (`ledger.annotation_line`): where and when it was logged.

    Attributes:
        at: When the line was logged, in epoch seconds.
        turn_wait, wait_merge, batched: The ledger's fields of those names, None when empty.
            `wait_merge` is empty for a landing that merged nothing.
        drain_wait: The ledger's field of that name, 0 for a line without it.
        exit, cause: The landing's exit code, None when empty, and the cause it named.
    """

    host: str
    pr: str
    at: float
    turn_wait: int | None
    wait_merge: int | None = None
    batched: int | None = None
    drain_wait: int = 0
    exit: int | None = None
    cause: str = ""


@dataclass(frozen=True)
class Released:
    """One landing's release line (`transitions.serial_released_line`)."""

    host: str
    pr: str
    at: float


def _kind(value: str) -> Kind | None:
    try:
        return Kind(value)
    except ValueError:
        return None


def _epoch(stamp: str) -> float | None:
    try:
        return float(stamp)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def _flag(value: str) -> bool | None:
    return {"true": True, "false": False}.get(value)


def _seconds(fields: dict[str, str], name: str) -> int | None:
    value = fields.get(name, "")
    return int(value) if value.isdigit() else None


def read(
    lines: list[str],
) -> tuple[list[Transition], list[Ledgered], list[Released], list[float]]:
    """The transitions among `lines` in the order of their `at`, the ledger lines, the release lines, and when a landing read a hold."""
    moves, ledgered, released, held = [], [], [], []
    for line in lines:
        m = _LINE.match(line.rstrip("\n"))
        if not m:
            continue
        fields = parse_logfmt(m["msg"])
        event, pr = fields.get("event"), fields.get("pr", "")
        if event == EVENT:
            try:
                at = float(fields["at"])
            except KeyError, ValueError:
                continue
            moves.append(
                Transition(
                    m["host"],
                    pr,
                    fields.get("from", ""),
                    fields.get("to", ""),
                    at,
                    _kind(fields.get("kind", "")),
                    _flag(fields.get("draft", "")),
                    _seconds(fields, "drain") or 0,
                    _flag(fields.get("tip", "")),
                    fields.get("verdict", ""),
                )
            )
        elif event == SERIAL_RELEASED:
            try:
                released.append(Released(m["host"], pr, float(fields["at"])))
            except KeyError, ValueError:
                continue
        elif event == HOLD_READ:
            try:
                held.append(float(fields["at"]))
            except KeyError, ValueError:
                continue
        elif event == ledger.EVENT and (logged := _epoch(m["ts"])) is not None:
            ledgered.append(
                Ledgered(
                    m["host"],
                    pr,
                    logged,
                    _seconds(fields, "turn_wait"),
                    _seconds(fields, "wait_merge"),
                    _seconds(fields, "batched"),
                    _seconds(fields, "drain_wait") or 0,
                    _seconds(fields, "exit"),
                    fields.get("cause", ""),
                )
            )
    moves.sort(key=lambda t: t.at)
    return moves, ledgered, released, held


def _ledger_line(steps: list[Transition], ledgered: list[Ledgered]) -> Ledgered | None:
    """The ledger line logged within `LEDGER_S` of the landing's verdict, or None."""
    last = steps[-1]
    if last.after != State.VERDICT:
        return None
    for line in ledgered:
        if (line.host, line.pr) == (
            last.host,
            last.pr,
        ) and 0 <= line.at - last.at <= LEDGER_S:
            return line
    return None


def _with_drain_wait(asks: tuple[Ask, ...], drain_wait: int) -> tuple[Ask, ...]:
    """`asks` with `drain_wait` on the last ask that held the turn and merged the PR.

    For a landing whose transition lines name no drain. The ledger sums the drain over every
    ask, and counts it in whole polls, so it can exceed that ask's hold. The ask takes at most
    its own hold of it.
    """
    for at in reversed(range(len(asks))):
        held = asks[at].held
        if asks[at].merged and held is not None:
            drained = replace(asks[at], drain_wait=min(float(drain_wait), held))
            return (*asks[:at], drained, *asks[at + 1 :])
    return asks


@dataclass
class _Open:
    """The ask a landing is in, while its transitions are read.

    `draft` and `tip` are None while a line from before the lines named them leaves them
    unknown, and `ran` is whether the ask has started a CI run, ahead of the turn or in it.
    `no_turn` is when the ask went on without the turn, or None.
    """

    asked: float
    gap: float
    draft: bool | None = None
    queued: float = 0.0
    taken: float = 0.0
    ran: bool = False
    lead: float = 0.0
    tested_from: float = 0.0
    testing: float = 0.0
    merged_at: float = 0.0
    tip: bool | None = None
    no_turn: float | None = None
    split: float | None = None

    def close(
        self,
        at: float | None,
        merged: bool,
        yielded: bool = False,
        drain: int = 0,
        red: bool = False,
    ) -> Ask:
        """The finished ask, whose turn ended at `at` with `drain` seconds of it drained.

        `at` is None when the ask never took the turn. `red` is whether it ended the landing
        with its own run red.
        """
        held = None if at is None else (self.merged_at or at) - self.taken
        return Ask(
            asked=self.asked,
            queued=self.queued,
            gap=self.gap,
            held=held,
            draft=bool(self.draft) or (held is None and merged),
            merged=merged,
            lead=self.lead,
            testing=self.testing,
            yielded=yielded,
            merging_members=at - self.merged_at
            if at is not None and self.merged_at
            else 0.0,
            drain_wait=0.0 if held is None else min(float(drain), held),
            tip=self.tip is not False,
            split=self.split,
            red=red,
        )


def _asks(steps: list[Transition]) -> tuple[Ask, ...]:
    """The asks a landing's transitions hold, up to the last one that finished."""
    asks: list[Ask] = []
    ended = 0.0
    ask: _Open | None = None
    for step in steps:
        if step.after == State.QUEUED:
            # A run dropped under the `next` grant leaves the landing in the same wait.
            if step.before != State.AHEAD:
                # DECIDED: the flag is the head the ask began with. A live `alone` answer that
                # drops it is a batch outcome, which the replay decides per policy itself.
                ask = _Open(step.at, step.at - ended if asks else 0.0, step.draft)
            continue
        if ask is None:
            continue
        if ask.no_turn is not None:
            if step.after in IN_TURN and step.after != State.MERGED:
                continue
            alone = ask.close(None, step.after == State.MERGED)
            asks.append(
                replace(
                    alone, draft=bool(ask.draft), without_turn=step.at - ask.no_turn
                )
            )
            ended, ask = step.at, None
            continue
        if step.after == State.AHEAD:
            ask.draft = ask.ran = True
            continue
        if step.before in _WAITING:
            ask.queued = step.at - ask.asked
            if step.after == State.HOLDING:
                ask.taken = step.at
                continue
            if step.after == State.NO_TURN:
                ask.no_turn = step.at
                continue
            asks.append(ask.close(None, step.after == State.MERGED))
        else:
            if step.after == State.TESTING:
                if not ask.ran:
                    ask.ran, ask.lead = True, step.at - ask.taken
                if ask.draft is None:
                    ask.draft = True
                if ask.tip is None:
                    ask.tip = step.tip
                ask.tested_from = step.at
            if step.before == State.TESTING:
                ask.testing += step.at - ask.tested_from
            if step.before == State.SPLIT and ask.split is None:
                ask.split = step.at - ask.taken - ask.lead
            if step.after == State.MERGED:
                ask.merged_at = step.at
            if step.after in IN_TURN or step.before not in IN_TURN:
                continue
            asks.append(
                ask.close(
                    step.at,
                    step.before == State.MERGED,
                    step.after == State.YIELDED,
                    step.drain,
                    step.after == State.VERDICT and step.verdict == Verdict.PR_CI_RED,
                )
            )
        ended, ask = step.at, None
    return tuple(asks)


def _runs(moves: list[Transition]) -> list[list[Transition]]:
    """The transitions of each land.sh process, in the order the processes started."""
    current: dict[tuple[str, str], list[Transition]] = {}
    runs = []
    for step in moves:
        key = (step.host, step.pr)
        if not step.before:
            current[key] = [step]
            runs.append(current[key])
        elif key in current:
            current[key].append(step)
    return runs


def _chains(runs: list[list[Transition]]) -> list[list[Transition]]:
    """Each landing's transitions, a continuation's joined to those of the run it continues.

    The parent's move into HandedOff and the continuation's first transition are dropped, and
    the continuation's next transition leaves the state the parent handed off from.
    """
    chains: list[list[Transition]] = []
    handed: dict[tuple[str, str], list[Transition]] = {}
    for run in runs:
        key = (run[0].host, run[0].pr)
        chain = handed.pop(key, None)
        if chain is not None and run[0].at - chain[-1].at <= HANDOFF_S:
            parent = chain.pop()
            if len(run) > 1:
                chain.append(replace(run[1], before=parent.before))
            chain.extend(run[2:])
        else:
            chain = list(run)
            chains.append(chain)
        if chain[-1].after == State.HANDED_OFF:
            handed[key] = chain
    return chains


def _past_merge(
    steps: list[Transition], kind: Kind, released: list[Released]
) -> tuple[float, float] | None:
    """When the landing's PR merged and when its span past the merge ended, or None for either unseen.

    The span ends at the verdict, or for a serial landing where it gave the serial lock up: at
    its release line within `RELEASE_S` of the verdict, or `UNLOGGED_RELEASE_S` past the
    verdict when the record holds none.
    """
    merged = next((step.at for step in steps if step.after == State.MERGED), None)
    verdict = steps[-1]
    if merged is None or verdict.after != State.VERDICT:
        return None
    if kind is not Kind.SERIAL:
        return merged, verdict.at
    for line in released:
        if (line.host, line.pr) == (verdict.host, verdict.pr) and (
            0 <= line.at - verdict.at <= RELEASE_S
        ):
            return merged, line.at
    return merged, verdict.at + UNLOGGED_RELEASE_S


def landings(lines: list[str], since: float, until: float) -> list[Landing]:
    """The landings among `lines` that started before `until`, each with its finished asks.

    A landing that started before `since` is context, so the lines' own start bounds how far
    back the context reaches. A landing starts at the transition with no `from`, and the
    processes that continue it after a hand-off belong to it wherever they start. A landing
    that made no ask and ran no CI of its own is left out.
    """
    moves, ledgered, released, _ = read(lines)
    found = []
    for steps in _chains(_runs(moves)):
        if steps[0].at >= until:
            continue
        own = tuple(
            (step.at, after.at)
            for step, after in itertools.pairwise(steps)
            if step.after == State.OWN_RUN
        )
        asks = _asks(steps)
        if asks or own:
            line = _ledger_line(steps, ledgered)
            if (
                line is not None
                and line.drain_wait
                and not any(step.drain for step in steps)
            ):
                asks = _with_drain_wait(asks, line.drain_wait)
            kinds = [step.kind for step in steps if step.kind]
            kind = kinds[-1] if kinds else Kind.OTHER
            found.append(
                Landing(
                    steps[0].host,
                    steps[0].pr,
                    asks,
                    own,
                    line.turn_wait if line else None,
                    kind,
                    _past_merge(steps, kind, released),
                    context=steps[0].at < since,
                )
            )
    return found


def _hold_bars(kind: Kind) -> bool:
    """Whether `schedule` bars a merge of `kind`, with no wait that clears it, while a hold holds."""
    queue = QueueState(
        Place("", kind=kind),
        Asks.MERGE,
        places=(),
        hold="held",
        in_window=False,
        first_budget_left=0,
        serial_lock=SerialLock.MINE,
        past_merge=False,
    )
    return queue_machine.schedule(queue) == [Barred(Rule.HOLD, Clears.NEVER)]


def holds(lines: list[str]) -> tuple[tuple[float, float], ...]:
    """When a `DEPLOY_HOLD` barred the kinds of PR it bars, as spans of epoch seconds, oldest first.

    The record shows a hold two ways: a landing that read one logged it
    (`transitions.HOLD_READ`), and a landing of a kind the hold bars was refused as it took
    the turn, inside its two merge budgets, with the exit code and the empty cause of
    `slots.refuse_before_run`'s refusal on its ledger line. Every other bar such a landing
    meets in its turn either waits with the turn given back, which moves it into Yielded,
    or lets its run start, and a refusal past its budgets is a wait that ran out. A landing of a kind the
    hold bars passes the merge rules where the record shows its run start in the turn, its
    move into Ahead or its PR's merge. A span runs from the last pass before a sign of a
    hold, since the hold began after it, to the first pass after the sign. With no pass
    before, it starts at the sign, and with none after, it lasts past the record's end.
    """
    moves, ledgered, _, signs = read(lines)
    barred = {kind for kind in Kind if _hold_bars(kind)}
    passes = []
    for steps in _chains(_runs(moves)):
        line = _ledger_line(steps, ledgered)
        ruled = line is not None and line.exit == LAND_GAVE_UP and not line.cause
        kind = Kind.OTHER
        for step in steps:
            kind = step.kind or kind
            if kind not in barred:
                continue
            took = step.before == State.HOLDING
            if (
                took
                and ruled
                and step.verdict == Verdict.REFUSED
                and step.at - steps[0].at < 2 * CI_TIMEOUT_S
            ):
                signs.append(step.at)
            if step.after in (State.AHEAD, State.MERGED) or (
                took and step.after == State.TESTING
            ):
                passes.append(step.at)
    signs.sort()
    passes.sort()
    spans: list[tuple[float, float]] = []
    for at in signs:
        if spans and at <= spans[-1][1]:
            continue
        start = max((p for p in passes if p < at), default=at)
        end = next((p for p in passes if p > at), math.inf)
        spans.append((start, end))
    return tuple(spans)
