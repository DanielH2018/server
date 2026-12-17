"""Replay a window's landings through `queue_machine.schedule` under a policy, to compare policies.

The replay holds no rule of the queue. Each poll of a waiting landing asks `schedule` for the
turn, as `turn._wait` does, and each holder with a draft asks it for the drafts to stack, as
`batch_members.choose` does. A `Policy` changes only what a landing reads, how it hears of a grant,
and the batch size `schedule` is given:

- `tickets` reads every other fresh ticket, as the queue has done since 2026-11-28 14:52 UTC;
- `race` reads none, so every poll that finds the turn free takes it, as before then;
- `pushed` hears of its grant the moment the turn frees, as a coordinator daemon would push
  it, so no poll gap passes between a release and the next take;
- `pipelined` gives a second landing the `next` grant, as `schedule` grants it, once the
  holder's run has started. Its run tests on top of the holder's batch, it merges no sooner
  than the holder gives the turn back, and a red batch ahead makes it run again from its
  first poll after that moment. It counts no job: the gain with no cap on concurrent jobs;
- `pipelined-capped` is the same, with the jobs in flight counted against
  `queue_machine.JOB_CAP` by `queue_machine.run_jobs`, the function the landing counts them
  with before it starts a run under the grant. It counts the batch runs the replay starts
  and every other Actions run of the window, in every workflow, as the landing does
  (`actions_jobs`). A run younger than `queue_machine.RUN_FANOUT_S` counts as a peak, so a
  run of any workflow that starts then holds the grant back. An older run counts the jobs
  GitHub listed it holding open. The run the replay starts in place of an ask's recorded
  run in the turn keeps that run's jobs, whatever drafts the replayed batch stacks, since
  the record names no batch's members. A holder's rerun after its red batch, a run under
  the `next` grant that a red batch ahead cuts short, and a run with no recorded run count
  by `jobs.RUN_JOBS`;
- `serial-last` gives a serial PR a ticket behind every other place, so it takes the turn
  only once no other landing stands in the line.

What the replay takes from the record (`sim/records.py`) and what it decides:

- Each landing asks first at its recorded time, and asks again its recorded gap after the
  ask before it ended. Its polls in the line fall every `records.Landing.poll_s` from its
  ask, the spacing its record shows. A poll that reads only the line keeps to
  `MERGE_POLL_S`, and one that reads the jobs API for the `next` grant runs longer by the
  reads, so the phase of a landing's polls drifts. Its wait reaches `merge_timeout` at the
  poll `turn._wait` counts it at, however long its polls ran.
- A holder holds the turn as long as the record shows. An ask that the record shows stacked
  holds it for the median of the window's draft holds when the replay leaves it to hold the
  turn itself, and an ask that never held and never merged gives the turn back at once.
- A batch is green when every PR in it merged in the record. A red batch splits, as
  `batch_stack._test` splits it: its members go back to the line to land alone, and the
  tip the holder publishes names its own PR alone. The members keep their tickets, so a
  member older than a draft that asks for the `next` grant withholds it. The batch splits
  where the record shows its holder's move out of Split (`records.Ask.split`). Where the
  record shows none, a holder whose PR merged splits at the end of its recorded hold and
  runs its own draft once more, and any other holder's batch splits as the holder gives
  the turn back.
- A green holder keeps the turn past its own merge while it merges the batch's members,
  for `member_merge_s` per member, the window's recorded time in Merged
  (`records.Ask.merging_members`) over its recorded members.
- Each landing has the `Kind` its records name (`records.Landing.kind`). A landing that
  takes the turn asks `schedule` for its merge, with no hold and no no-promotion window.
  The serial lock is the replay's own: a serial landing takes it with the turn and holds it
  past its replayed merge for as long as its record held it from its merge, past its verdict
  (`records.Landing.past_merge`). It answers whether the serial lock is another's.
- Every landing whose PR merges is past its merge from its replayed merge for as long as its
  record ran from its merge to its verdict, or for a serial landing to its release of the
  serial lock. `schedule` bars a serial PR's merge while any
  such span lasts (`Clears.VERDICTS`), so a serial holder waits in the turn until the last
  of them ends, and merges then. As `slots._wait_out` does, it waits `queue_machine.DRAIN_S`
  at most: past that the landing is refused, gives the turn back with its PR unmerged, and
  asks no more. Each recorded hold counts the drain it waited live, so the replay takes that
  ask's own drain (`records.Ask.drain_wait`) out of the hold before it adds the drain it
  replays. Any other hold replays with its recorded drain in it.
- A holder publishes the tip its run tests, which the `next` grant stacks on, once the run
  has started. A holder that stacks no draft publishes none when its record shows it
  published none (`records.Ask.tip`), such as when its branch update failed. A holder that
  stacks drafts always publishes, as `batch_stack._test` does. A landing under the `next`
  grant whose holder's batch is red runs again from its first poll after that holder's
  release, and publishes its tip only once that run has started.
- Neither the `next` grant nor a holder's stack asks the rules a draft must pass to join a
  batch (`slots.bar_member`), because the record logs no bar that refused one. A landing
  starts no run under the grant while such a bar holds, and a holder leaves the draft out.
  On 2026-12-10 one barred every k8s PR from after 15:32:45 to before 16:00:31 UTC, and no
  log names it: a `DEPLOY_HOLD`, or a failed read of it. The replay gives PR 11754 the
  `next` grant under PR 11753 at 15:55:38 there, where the record shows none.
- A landing that started before the window (`records.Landing.context`) takes part in the
  replay, so its turn, its serial lock and its span past its merge bar the window's
  landings. Its takes, waits and merges count in none of the `Day`'s figures.
- A landing the answer bars to wait with the turn given back (`queue_state.OUT_OF_TURN`),
  for a serial PR's yield to the line or for a live serial landing, gives the turn back at
  once, and asks again once a poll finds the bar cleared. The replay therefore drops the
  recorded asks that ended in such a yield, and the next ask starts where the first of them
  did: each of a serial landing's yields, and each yield of a landing the serial lock bars
  that the record shows inside a serial landing's span past its merge.
  Out of the turn, a landing polls on the grid of the time its record shows it asked again,
  since real polls drift, and their phase decides which landing rejoins first.
- A landing whose wait for the turn reaches `merge_timeout` goes on without the turn, as
  `turn._wait` does. The poll at the timeout still tries for the turn first. A draft a
  holder stacked times out too, and leaves the batch. The landing asks no more. It merges
  its PR when the record shows the ask merged, after the time the record shows it took
  without the turn (`records.Ask.without_turn`) or held the turn. A landing under the
  `next` grant whose holder gives the turn back only after its timeout runs its batch in
  Ahead until then. At the timeout it gives the grant up, its run stops, and it goes on
  without the turn.
- An ask the record shows went on without the turn is a draft only when its line into
  Queued says so. When the replay gives it the turn, it holds the turn for the time it
  took without it.
- Any other step out of the turn, such as a wait for a rate limit, replays as its recorded
  gap. A record names no reason for a move into Yielded, so a wait for a rate limit is
  dropped where it falls among the yields the replay decides.

The turn wait counts `MERGE_POLL_S` for each whole poll, however long the poll ran, as
`turn._wait` counts it into the ledger's `turn_wait`. A landing that takes the `next` grant waits until its first poll after the holder ahead of it
gives the turn back, because `turn._wait` counts its polls in Ahead too and takes the turn at
a poll.
"""

import heapq
import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    OUT_OF_TURN,
    Asks,
    Barred,
    Clears,
    Fact,
    Kind,
    Next,
    Place,
    QueueState,
    Read,
    SerialLock,
    Stack,
    TakeSerialLock,
    Turn,
)
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.sim.asks import replayed_asks
from deploy_tools.land_lib.sim.jobs import (
    ActionsRun,
    actions_jobs,
    in_turn,
    replayed,
)
from deploy_tools.land_lib.sim.records import Ask, Landing

# Added to a serial PR's ticket under `serial-last`: more milliseconds than any epoch holds.
_BEHIND = 10**15


@dataclass(frozen=True)
class Policy:
    """One way of serving the turn: what a landing reads, how a grant reaches it, the batch.

    Attributes:
        depth: How many landings may have a batch's run in flight at once: the turn's
            holder, and past 1 the landing that holds the `next` grant.
        capped: Whether the `next` grant counts the jobs in flight against the job cap.
        serial_last: Whether a serial PR's ticket stands behind every other place's.
    """

    name: str
    tickets: bool = True
    pushed: bool = False
    max_stacked: int = queue_machine.MAX_STACKED
    depth: int = 1
    capped: bool = False
    serial_last: bool = False


POLICIES = (
    Policy(f"tickets-{queue_machine.MAX_STACKED}"),
    Policy("tickets-4", max_stacked=4),
    Policy(f"race-{queue_machine.MAX_STACKED}", tickets=False),
    Policy(f"pushed-{queue_machine.MAX_STACKED}", pushed=True),
    Policy(f"pipelined-{queue_machine.MAX_STACKED}", depth=2),
    Policy(f"pipelined-capped-{queue_machine.MAX_STACKED}", depth=2, capped=True),
    Policy(f"serial-last-{queue_machine.MAX_STACKED}", serial_last=True),
)


@dataclass(frozen=True)
class Take:
    """One take of the turn: who took it, when it asked, and the drafts it stacked."""

    pr: str
    asked: float
    taken: float
    released: float
    stacked: tuple[str, ...] = ()


@dataclass(frozen=True)
class Day:
    """What a window of landings came to, recorded or replayed.

    Attributes:
        takes: Every take of the turn, in the order taken.
        waits: The turn wait of each landing that asked for the turn, in seconds of whole polls,
            in the order of the landings.
        merged: For each landing that merged its PR, when it first asked for the turn and when
            the PR merged.
        runs: The start and end of each CI run, in the turn and outside it.
    """

    name: str
    takes: tuple[Take, ...]
    waits: tuple[int, ...]
    merged: tuple[tuple[float, float], ...]
    runs: tuple[tuple[float, float], ...]


def counted(seconds: float, poll_s: float) -> int:
    """`seconds` of waiting as `turn._wait` counts them: `MERGE_POLL_S` for each whole poll of `poll_s`."""
    return MERGE_POLL_S * int((seconds + 0.001) // poll_s)


def first_poll(asked: float, at: float, poll_s: float) -> float:
    """The first poll at or after `at` of a landing that asked at `asked` and polls every `poll_s`."""
    return asked + poll_s * math.ceil((at - asked - 0.001) / poll_s)


# A release or a split at the same moment as a poll goes first, so the poll sees it.
# A poll at `merge_timeout` tries for the turn before the landing goes on without it.
_ORDER = dict(release=0, split=0, ask=1, rejoin=1, poll=2, timeout=3, lapse=3)


@dataclass(eq=False)
class _Waiter:
    """One landing as the replay moves it: the ask it is in and what it has waited."""

    landing: Landing
    ticket: int
    asks: tuple[Ask, ...] = ()
    index: int = 0
    asked: float = 0.0
    waited: int = 0
    draft: bool = False
    batch: "_Batch | None" = None

    @property
    def ask(self) -> Ask:
        return self.asks[self.index]

    @property
    def timeout_s(self) -> float:
        """The seconds from its ask to its poll at `merge_timeout`, which `turn._wait` counts in polls."""
        return math.ceil(CI_TIMEOUT_S / MERGE_POLL_S) * self.landing.poll_s

    def place(self, policy: Policy) -> Place:
        head = self.landing.pr if self.draft else ""
        ticket = self.ticket if policy.tickets else 0
        if policy.serial_last and self.landing.kind is Kind.SERIAL:
            ticket += _BEHIND
        return Place(self.landing.pr, head, ticket, self.landing.kind)


@dataclass(eq=False)
class _Batch:
    """The drafts one holder stacked, when it gives the turn back, and whether it has.

    Attributes:
        tip_at: When the holder publishes the tip its run tests: once the run has started
            and the holder holds the turn. Never, for a holder that starts no run, or that
            stacks no draft and whose record shows it published no tip (`records.Ask.tip`).
        refused: Whether the holder's landing ended at `released` with its PR unmerged,
            because its wait in the turn for the verdicts passed `queue_machine.DRAIN_S`.
        split_at: When a red batch splits, and its members go back to the line to land
            alone while the holder tests its own PR. Never, for a batch that does not split.
    """

    members: list[_Waiter]
    green: bool
    released: float = 0.0
    settled: bool = False
    tip_at: float = math.inf
    refused: bool = False
    split_at: float = math.inf


@dataclass
class _Replay:
    """The replay's state as its events move it.

    Attributes:
        member_merge_s: The seconds a green holder keeps the turn for each member it merges.
        actions: The window's Actions runs outside the turn, which the `next` grant counts
            beside the runs the replay starts.
        recorded: The recorded CI run of each ask that ran one in the turn, keyed by
            `Ask.tested`, whose jobs the run the replay starts in its place keeps.
        serial_owner: The serial landing that last took the replayed serial lock.
        serial_until: When that landing gives the serial lock up.
        past_merge: Each replayed merge's span to its verdict, with the landing it is of.
        runs: Each CI run the replay starts, which the `next` grant counts.
        window_runs: Those of `runs` a landing that started in the window starts.
    """

    policy: Policy
    hold_for_stacked: float
    member_merge_s: float
    actions: tuple[ActionsRun, ...]
    recorded: dict[float, ActionsRun]
    serial_owner: _Waiter | None = None
    serial_until: float = -math.inf
    events: list[tuple[float, int, int, str, _Waiter]] = field(default_factory=list)
    line: list[_Waiter] = field(default_factory=list)
    holders: list[_Waiter] = field(default_factory=list)
    takes: list[Take] = field(default_factory=list)
    merged: list[tuple[float, float]] = field(default_factory=list)
    runs: list[ActionsRun] = field(default_factory=list)
    window_runs: list[tuple[float, float]] = field(default_factory=list)
    past_merge: list[tuple[float, float, _Waiter]] = field(default_factory=list)
    _seq: itertools.count = field(default_factory=itertools.count)

    def at(self, when: float, what: str, waiter: _Waiter) -> None:
        heapq.heappush(self.events, (when, _ORDER[what], next(self._seq), what, waiter))

    def run(self) -> None:
        while self.events:
            when, _, _, what, waiter = heapq.heappop(self.events)
            handle = {
                "ask": self._on_ask,
                "poll": self._on_poll,
                "rejoin": self._on_rejoin,
                "release": self._on_release,
                "split": self._on_split,
                "timeout": self._on_timeout,
                "lapse": self._on_lapse,
            }
            handle[what](when, waiter)

    def _on_ask(self, now: float, waiter: _Waiter) -> None:
        waiter.asked = now
        waiter.draft = waiter.ask.draft or waiter.ask.past_wait is None
        self.line.append(waiter)
        if self.policy.pushed:
            self.at(now + waiter.timeout_s, "timeout", waiter)
            self._push(now)
        else:
            self._on_poll(now, waiter)

    def _on_poll(self, now: float, waiter: _Waiter) -> None:
        if self._heard(now, waiter):
            return
        if self._free() and waiter.batch is None and self._granted(now, waiter):
            self._take_or_yield(now, waiter)
        elif self._timed_out(now, waiter):
            self._go_without_turn(now, waiter)
        else:
            self.at(now + waiter.landing.poll_s, "poll", waiter)

    def _on_timeout(self, now: float, waiter: _Waiter) -> None:
        if waiter in self.line and self._timed_out(now, waiter):
            self._go_without_turn(now, waiter)

    def _timed_out(self, now: float, waiter: _Waiter) -> bool:
        """Whether the waiter's wait in the line has reached `merge_timeout`."""
        return now - waiter.asked + 0.001 >= waiter.timeout_s

    def _go_without_turn(self, now: float, waiter: _Waiter) -> None:
        """Leave the line without the turn, as `turn._wait` does at `merge_timeout`.

        A draft a holder stacked leaves its batch too.
        """
        self._leave(now, waiter)
        if waiter.batch is not None:
            waiter.batch.members.remove(waiter)
            waiter.batch = None
        self._merge_without_turn(now, waiter)

    def _merge_without_turn(self, now: float, waiter: _Waiter) -> None:
        """Count the merge of a landing that went on without the turn at `now`, if it merges.

        The landing asks no more. It merges its PR when the ask's record shows it merged,
        after the time the record shows it took without the turn, or in the turn.
        """
        alone = waiter.ask.past_wait
        if waiter.ask.merged:
            after = self.hold_for_stacked if alone is None else alone
            self._count_merges(now + after, [waiter])

    def _serial_live(self, now: float, waiter: _Waiter) -> bool:
        """Whether a serial landing other than `waiter` holds the replayed serial lock."""
        owner = self.serial_owner
        return owner is not None and owner is not waiter and now < self.serial_until

    def _past_merge_ends(self, now: float, waiter: _Waiter) -> list[float]:
        """When each landing other than `waiter` that is past its merge at `now` reaches its verdict."""
        return [
            end
            for start, end, other in self.past_merge
            if other is not waiter and start <= now < end
        ]

    def _merge_bar(self, now: float, waiter: _Waiter) -> Barred | None:
        """What `schedule` bars the waiter's merge with, from the facts the replay holds.

        A serial holder of the turn holds the serial lock, which it took with the turn.
        """
        spent = now - waiter.landing.asks[0].asked
        live = self._serial_live(now, waiter)
        mine = waiter in self.holders and waiter.landing.kind is Kind.SERIAL
        queue = QueueState(
            waiter.place(self.policy),
            Asks.MERGE,
            places=self._others(waiter),
            hold="",
            in_window=False,
            first_budget_left=int(CI_TIMEOUT_S - spent),
            serial_lock=SerialLock.MINE if mine else None,
            past_merge=bool(self._past_merge_ends(now, waiter)),
        )
        while True:
            [grant] = queue_machine.schedule(queue)
            if grant == Read(Fact.SERIAL_LOCK):
                lock = SerialLock.ANOTHERS if live else SerialLock.FREE
                queue = replace(queue, serial_lock=lock)
            elif grant == TakeSerialLock():
                lock = SerialLock.ANOTHERS if live else SerialLock.MINE
                queue = replace(queue, serial_lock=lock)
            else:
                return grant if isinstance(grant, Barred) else None

    def _steps_out(self, now: float, waiter: _Waiter) -> bool:
        """Whether `schedule` bars the waiter's merge to wait with the turn given back."""
        bar = self._merge_bar(now, waiter)
        return bar is not None and bar.clears in OUT_OF_TURN

    def _take_or_yield(self, now: float, waiter: _Waiter) -> bool:
        """Take the turn, or leave the line when the merge is barred out of the turn."""
        if self._steps_out(now, waiter):
            self._leave(now, waiter)
            rejoin = first_poll(waiter.ask.asked, now + MERGE_POLL_S, MERGE_POLL_S)
            self.at(rejoin, "rejoin", waiter)
            return False
        self._take(now, waiter)
        return True

    def _on_rejoin(self, now: float, waiter: _Waiter) -> None:
        if self._steps_out(now, waiter):
            rejoin = first_poll(waiter.ask.asked, now + MERGE_POLL_S, MERGE_POLL_S)
            self.at(rejoin, "rejoin", waiter)
        else:
            self._on_ask(now, waiter)

    def _heard(self, now: float, waiter: _Waiter) -> bool:
        """Whether the waiter's batch has settled: it then leaves merged, or lands alone."""
        batch = waiter.batch
        if batch is None or not batch.settled:
            return False
        waiter.batch = None
        if not batch.green:
            waiter.draft = False
            return False
        self._leave(now, waiter)
        return True

    def _others(self, waiter: _Waiter) -> tuple[Place, ...]:
        return tuple(
            w.place(self.policy)
            for w in self.line
            if w is not waiter and not (w.batch and w.batch.settled and w.batch.green)
        )

    def _first(self, waiter: _Waiter) -> bool:
        others = self._others(waiter) if self.policy.tickets else ()
        state = QueueState(waiter.place(self.policy), Asks.TURN, others)
        return any(isinstance(g, Turn) for g in queue_machine.schedule(state))

    def _granted(self, now: float, waiter: _Waiter) -> bool:
        """Whether `waiter` may take the turn, or the `next` grant while a holder has it."""
        if not self.holders:
            return self._first(waiter)
        ahead = self.holders[-1].batch
        if ahead is None or now < ahead.tip_at:
            return False
        prs = (self.holders[-1].landing.pr, *(m.landing.pr for m in ahead.members))
        jobs = actions_jobs((*self.runs, *self.actions), now)
        state = QueueState(
            waiter.place(self.policy),
            Asks.NEXT,
            self._others(waiter),
            ahead=prs,
            jobs=jobs if self.policy.capped else 0,
        )
        return queue_machine.schedule(state) == [Next()]

    def _free(self) -> bool:
        return len(self.holders) < self.policy.depth

    def _push(self, now: float) -> None:
        if not self._free():
            return
        for waiter in list(self.line):
            self._heard(now, waiter)
        for waiter in sorted(self.line, key=lambda w: (w.ticket, w.landing.pr)):
            if (
                waiter.batch is None
                and self._granted(now, waiter)
                and self._take_or_yield(now, waiter)
            ):
                return

    def _leave(self, now: float, waiter: _Waiter) -> None:
        self.line.remove(waiter)
        waiter.waited += (
            int(now - waiter.asked)
            if self.policy.pushed
            else counted(now - waiter.asked, waiter.landing.poll_s)
        )

    def _take(self, now: float, waiter: _Waiter) -> None:
        ahead = self.holders[-1].batch if self.holders else None
        # Under the `next` grant the landing waits on in Ahead until its first poll after the release.
        poll_s = waiter.landing.poll_s
        left = (
            max(now, first_poll(waiter.asked, ahead.released, poll_s)) if ahead else now
        )
        if left - waiter.asked > waiter.timeout_s + 0.001:
            self._run_ahead_until_timeout(now, waiter)
            return
        self._leave(left, waiter)
        self.holders.append(waiter)
        ask = waiter.ask
        drains = waiter.landing.kind is Kind.SERIAL and ask.merged
        hold, lead, testing = ask.past_wait, ask.lead, ask.testing
        if hold is None:
            hold = self.hold_for_stacked if ask.merged else 0.0
            lead, testing = 0.0, hold
        elif drains:
            hold -= ask.drain_wait
        members = self._stack(waiter) if waiter.draft else []
        red_ahead = ahead is not None and not ahead.green
        if testing:
            self._start_run(waiter, now + lead, testing, typical=red_ahead)
        batch = _Batch(members, ask.merged and all(m.ask.merged for m in members))
        red = bool(members) and not batch.green
        rerun = red and ask.split is None and ask.merged
        if rerun:
            self._start_run(waiter, now + hold, testing, typical=True)
            hold += testing
        if batch.green:
            hold += self.member_merge_s * len(members)
        batch.released = now + hold
        if testing and (members or ask.tip):
            batch.tip_at = max(now + lead, ahead.released if ahead else now)
        if ahead and ahead.green:
            batch.released = max(batch.released, ahead.released + hold - lead - testing)
        elif red_ahead:
            self._start_run(waiter, left + lead, testing)
            batch.released = left + hold
            batch.tip_at = max(batch.tip_at, left + lead)
        if red and ask.split is not None:
            batch.split_at = batch.released - (hold - lead - ask.split)
        elif rerun:
            batch.split_at = batch.released - testing
        if drains:
            drained = self._drained(batch.released, waiter)
            batch.refused = drained is None
            batch.green = batch.green and not batch.refused
            if drained is None:
                batch.released += queue_machine.DRAIN_S
            else:
                batch.released = drained
        merges = ask.merged and not batch.refused
        span = waiter.landing.past_merge
        if waiter.landing.kind is Kind.SERIAL and merges and span:
            self.serial_owner = waiter
            self.serial_until = batch.released + span[1] - span[0]
        merging = [waiter] if merges else []
        merging += members if batch.green else []
        for merger in merging:
            if merger.landing.past_merge:
                start, end = merger.landing.past_merge
                self.past_merge.append(
                    (batch.released, batch.released + end - start, merger)
                )
        for member in members:
            member.batch = batch
        waiter.batch = batch
        stacked = tuple(m.landing.pr for m in members)
        if not waiter.landing.context:
            self.takes.append(
                Take(waiter.landing.pr, waiter.asked, now, batch.released, stacked)
            )
        if batch.split_at < batch.released:
            self.at(batch.split_at, "split", waiter)
        self.at(batch.released, "release", waiter)

    def _on_split(self, _now: float, holder: _Waiter) -> None:
        """Send the members of the holder's red batch back to the line, to land alone."""
        batch = holder.batch
        if batch is None:
            return
        for member in batch.members:
            member.batch = None
            member.draft = False
        batch.members.clear()

    def _run_ahead_until_timeout(self, now: float, waiter: _Waiter) -> None:
        """Hold the `next` grant and run the batch until `merge_timeout`, which comes first.

        The holder ahead gives the turn back after this landing's timeout, so `turn._wait`
        gives the grant up in Ahead, the run stops, and the landing goes on without the turn.
        """
        timeout = waiter.asked + waiter.timeout_s
        self._leave(timeout, waiter)
        self.holders.append(waiter)
        ask = waiter.ask
        lead, testing = ask.lead, ask.testing
        if ask.past_wait is None:
            lead, testing = 0.0, self.hold_for_stacked
        start = now + lead
        if testing and start < timeout:
            self._start_run(waiter, start, min(testing, timeout - start))
        self.at(timeout, "lapse", waiter)

    def _on_lapse(self, now: float, waiter: _Waiter) -> None:
        self.holders.remove(waiter)
        self._merge_without_turn(now, waiter)

    def _start_run(
        self, waiter: _Waiter, start: float, length: float, typical: bool = False
    ) -> None:
        """Start a CI run for `waiter`'s ask.

        Args:
            typical: Whether the run stands for no run the record shows, so it counts by
                `jobs.RUN_JOBS` rather than by the jobs of the ask's recorded run in the turn.
                Only one run the replay starts for an ask stands for that recorded run.
        """
        recorded = None if typical else self.recorded.get(waiter.ask.tested)
        self.runs.append(replayed(recorded, start, length))
        if not waiter.landing.context:
            self.window_runs.append((start, start + length))

    def _drained(self, merge_at: float, waiter: _Waiter) -> float | None:
        """When the holder merges, waiting in the turn for any `Clears.VERDICTS` bar at `merge_at`.

        Returns:
            `merge_at`, or the last verdict of the landings past their merge that bar it, or
            None when that verdict comes more than `queue_machine.DRAIN_S` after `merge_at`,
            which refuses the landing.
        """
        bar = self._merge_bar(merge_at, waiter)
        if bar is None or bar.clears is not Clears.VERDICTS:
            return merge_at
        last = max(self._past_merge_ends(merge_at, waiter))
        return last if last - merge_at <= queue_machine.DRAIN_S else None

    def _stack(self, holder: _Waiter) -> list[_Waiter]:
        drafts = {w.landing.pr: w for w in self.line if w.draft and w.batch is None}
        state = QueueState(
            holder.place(self.policy),
            Asks.MEMBERS,
            tuple(w.place(self.policy) for w in drafts.values()),
        )
        grants = queue_machine.schedule(state, max_stacked=self.policy.max_stacked)
        return [drafts[g.place.pr] for g in grants if isinstance(g, Stack)]

    def _on_release(self, now: float, waiter: _Waiter) -> None:
        self.holders.remove(waiter)
        batch = waiter.batch
        waiter.batch = None
        if batch is not None:
            batch.settled = True
            if batch.green:
                self._count_merges(now, batch.members)
        if waiter.ask.merged:
            if batch is None or not batch.refused:
                self._count_merges(now, [waiter])
        elif waiter.index + 1 < len(waiter.asks):
            waiter.index += 1
            self.at(now + waiter.ask.gap, "ask", waiter)
        if self.policy.pushed:
            self._push(now)

    def _count_merges(self, now: float, waiters: list[_Waiter]) -> None:
        self.merged.extend(
            (w.landing.asks[0].asked, now) for w in waiters if not w.landing.context
        )


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else 0.0


def replay(
    landings: list[Landing], policy: Policy, actions: Sequence[ActionsRun] = ()
) -> Day:
    """The window's landings served by `policy`, from their recorded asks.

    The landings that started before the window are served too, and counted in no figure.

    Args:
        actions: The window's Actions runs on every branch, the landings' own runs among
            them. The replay starts each holder's run in the turn itself, so
            `jobs.in_turn` takes those runs out, and each replayed run keeps its recorded jobs.
    """
    asks = [a for la in landings for a in la.asks]
    holds = [a.held for a in asks if a.draft and a.held is not None]
    own_runs = tuple(run for la in landings if not la.context for run in la.own_runs)
    spans = [la.past_merge for la in landings if la.kind is Kind.SERIAL]
    serial_spans = [span for span in spans if span]
    members = sum(1 for a in asks if a.merged and a.held is None)
    member_merge_s = sum(a.merging_members for a in asks) / members if members else 0.0
    sim = _Replay(policy, _median(holds), member_merge_s, *in_turn(actions, asks))
    waiters = []
    for landing in landings:
        if not landing.asks:
            continue
        asks = replayed_asks(landing, serial_spans)
        waiter = _Waiter(landing, int(landing.asks[0].asked * 1000), asks)
        waiters.append(waiter)
        sim.at(landing.asks[0].asked, "ask", waiter)
    sim.run()
    runs = [*own_runs, *sim.window_runs]
    return Day(
        policy.name,
        tuple(sim.takes),
        tuple(w.waited for w in waiters if not w.landing.context),
        tuple(sim.merged),
        tuple(runs),
    )
