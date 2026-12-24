"""A landing's state, written at each change: a state record on the turn host and a syslog line.

`Transitions` is the one writer of the states `core.landing_state.State` names, and each
`Landing` owns one. Nothing in the landing decides on what it writes.

Each state change writes two records:

- **A state record**, `<pr>.<uid>.state` in the line's directory on `TURN_HOST`, replaced by
  a rename (`line.py`'s `record` operation). A landing on another host writes it through ssh, as
  it writes its place in the line. It is one JSON object: `pr`, `host`, `pid`, `state`,
  `since` (epoch seconds), `history` (each state before it, with its `since`), `progress`
  (`done`, `total` and `what`, or null), `verdict`, `reason`, `cause`, `tags` and `next`.
  `reason` is "" but in two states. In `yielded` it names what the landing gave the turn
  back to wait for, in the words that complete "gave the landing turn back". In `queued`
  and `ahead` it names why the waiting draft holds no `next` grant, in a sentence that
  starts "no next grant: " (`batch.forming`), or is "". A changed reason in the same
  state rewrites the record and writes no transition line. The record stays
  after the verdict and names it, with the rest of its `Ending`: `cause`, `tags` and `next`
  are "", an empty list and "" in every other state. A record whose `pid` is gone and whose
  state is not `verdict` is a landing that died. A landing stopped before it entered a state or
  read whether its PR had merged writes none (`land._record`), so an earlier landing's stands. A PR landed by two users has a record from
  each, and the newest `since` is the live one.
- **A transition line**, logfmt through `Tools.logger`:
  `event=land_transition pr=<n> from=<state> to=<state> at=<epoch seconds> verdict=<v>`.
  `from` is empty for the first state, and only the line into `verdict` names a verdict.
  A line into `queued` names `kind=<k>`, the PR's `queue_state.Kind` at the head that
  asks, once the merge wait has read it (`merge.take`). It ends with `draft=true` when the
  landing asks with a draft's head, which a holder may stack (`turn._wait`), and
  `draft=false` when it asks with none. A head an `alone` answer drops later in the same
  wait writes no new line.
  A line out of the turn, from a state of `landing_state.IN_TURN` to one outside it, ends with
  `drain=<seconds>` when the landing waited in that turn for the verdicts of the landings past
  their merge: the seconds of the ledger's `drain_wait` it counted since it took the turn.
  A line into `testing` ends with `tip=true` when the landing has published a commit for the
  `next` grant to stack on (`next_grant.publish`) since it took the turn, and `tip=false`
  when it has published none. A landing takes the turn as it enters `holding`. A landing
  that adopts a turn handed over to it (`turn._adopt`) enters no `holding`: it holds the
  turn from its first state, so its first line out of the turn counts from there, past the
  drain its ledger inherited (`fresh.inherit_ledger`).
  The event is not named `landing...`, because the Landings board selects its lines with
  `|= "event=landing"`, which would count each transition as a landing.

A landing that holds the serial lock gives it up after its verdict (`slots.give_up_serial`),
and `serial_released` then logs one more line through `Tools.logger`:
`event=land_serial_released pr=<n> at=<epoch seconds>`. The lock bars other landings' merges
until then.

A landing that reads a `DEPLOY_HOLD` that bars k8s and serial PRs (`slots`, for its own PR or
a draft it would stack) logs `event=land_hold pr=<n> at=<epoch seconds> hold=<why>`, at
each such read. That bar refuses a landing in its turn, withholds the `next` grant and leaves
a draft out of a batch, and neither a transition line nor the state record names it.

DECIDED: keep the queue's debugging fields and events, though no code reads them (#12983).
They are `kind=`, `draft=`, `drain=`, `tip=`, `land_serial_released` and `land_hold`, a record
for a person who debugs the landing queue with `scripts/diagnostics/probe.py loki-query`.

`progress` rewrites the state record alone, and only when the triple changes.

Neither write ever fails a landing. The first state record that fails to write stops the
record until the verdict, so a turn host that does not answer costs one ssh timeout for the
states and progress, not one per write. The verdict's record is tried once all the same: a
turn host that answers again by then holds the landing's end, not a state it left. The
transition lines go on.
"""

import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Protocol

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core.landing_state import IN_TURN, State
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.outcome import Ending, say

from lib import host_modules
from host_lib import logfmt

EVENT = "land_transition"
SERIAL_RELEASED = "land_serial_released"
HOLD_READ = "land_hold"
# What a count of progress counts: a CI read's check-runs, `land_wait`'s Kustomizations.
CHECKS = "checks finished"
KUSTOMIZATIONS = "Kustomizations ready"
# What a record names beside its verdict in every state but `verdict`.
NO_ENDING = Ending()


def transition_line(
    pr: str,
    before: str,
    after: str,
    at: float,
    verdict: str,
    kind: Kind | None = None,
    draft: bool | None = None,
    drain: int = 0,
    tip: bool | None = None,
) -> str:
    """The logfmt line for a move from `before` ("" for none) to `after` at `at` epoch seconds.

    `kind` and `draft`, when given, end the line as `kind=<value>` and `draft=true|false`,
    a `drain` above 0 as `drain=<seconds>`, and a `tip` given as `tip=true|false`.
    """
    fields = {
        "event": EVENT,
        "pr": pr or "unknown",
        "from": before,
        "to": after,
        "at": f"{at:.3f}",
        "verdict": verdict,
    }
    if kind is not None:
        fields["kind"] = kind.value
    if draft is not None:
        fields["draft"] = "true" if draft else "false"
    if drain:
        fields["drain"] = str(drain)
    if tip is not None:
        fields["tip"] = "true" if tip else "false"
    return logfmt(fields)


def serial_released_line(pr: str, at: float) -> str:
    """The logfmt line for a landing of `pr` that gave the serial lock up at `at` epoch seconds."""
    return logfmt({"event": SERIAL_RELEASED, "pr": pr or "unknown", "at": f"{at:.3f}"})


def hold_read(logger: Callable[[str], None], pr: str, at: float, hold: str) -> None:
    """Log through `logger` that a landing of `pr` read at `at` the hold `hold`.

    The hold bars k8s and serial PRs. A failed send is ignored, as for every other line.
    """
    text = logfmt(
        {"event": HOLD_READ, "pr": pr or "unknown", "at": f"{at:.3f}", "hold": hold}
    )
    with contextlib.suppress(Exception):
        logger(text)


@dataclass(frozen=True)
class Progress:
    """How far a landing is through its state: `done` of `total` `what`."""

    done: int
    total: int
    what: str


class Boundaries(Protocol):
    """The fields of `Tools` the writer uses, named here so this module imports no `Tools`."""

    now: Callable[[], float]
    logger: Callable[[str], None]
    hostname: Callable[[], str]
    line: Callable[..., str] | None


class Transitions:
    """The states one landing has entered, and the writer of both records at each change.

    Attributes:
        kind: What the PR changes at the head that asks for the turn next, which the line
            into `queued` names; None until the merge wait reads it.
        published: Whether the landing has published a commit for the `next` grant to stack
            on since it took the turn, which the line into `testing` names.

    Args:
        pr: The PR the landing lands.
        tools: The landing's `Tools`. None writes nothing, for a batch member, whose own
            landing writes its PR's records.
        drained: The seconds of the ledger's `drain_wait` so far. A line out of the turn
            names those counted since the landing took the turn.
    """

    def __init__(
        self, pr: str, tools: Boundaries | None, drained: Callable[[], int] = lambda: 0
    ) -> None:
        self._pr = pr
        self._tools = tools
        self._host = tools.hostname() if tools else ""
        self._line = (
            None if tools is None else tools.line or line.at_turn_host(self._host)
        )
        self._record_down = False
        self.state: State | None = None
        self._since = 0.0
        self._history: list[tuple[State, float]] = []
        self._progress: Progress | None = None
        self._verdict = ""
        self._reason = ""
        self._ending = NO_ENDING
        self.kind: Kind | None = None
        self._draft = False
        self.published = False
        self._drained = drained
        self._drained_at_take = 0

    def enter(self, state: State, reason: str = "", draft: bool | None = None) -> None:
        """Move into `state`, unless the landing has its verdict.

        A landing already in `state` writes only a changed `reason`, and no transition line.

        Args:
            reason: What the landing waits for in `state`; the next state clears it.
            draft: Whether the landing asks for the turn with a draft's head, which each
                later line into `queued` names; None keeps what the last ask gave.
        """
        if draft is not None:
            self._draft = draft
        self._move(state, "", reason, NO_ENDING)

    def end(self, verdict: str, ending: Ending = NO_ENDING) -> None:
        """Move into `State.VERDICT`, naming `verdict` and `ending`. Later calls change nothing."""
        self._move(State.VERDICT, verdict, "", ending)

    def serial_released(self) -> None:
        """Write the release line, naming now as when the landing gave the serial lock up.

        It writes after the verdict too, since a landing gives the lock up last.
        """
        tools = self._tools
        if tools is None:
            return
        with contextlib.suppress(Exception):
            tools.logger(serial_released_line(self._pr, tools.now()))

    def progress(self, done: int, total: int, what: str) -> None:
        """Record how far the landing is through its state; a new state clears it."""
        now = Progress(done, total, what)
        if self._tools is None or now == self._progress:
            return
        self._progress = now
        self._write()

    def counter(self, what: str) -> Callable[[int, int], None]:
        """`progress` for `what`, as the `(done, total)` callback a read takes."""
        return lambda done, total: self.progress(done, total, what)

    def _move(self, state: State, verdict: str, reason: str, ending: Ending) -> None:
        tools = self._tools
        if tools is None or self.state is State.VERDICT:
            return
        if state is self.state:
            if reason != self._reason:
                self._reason = reason
                self._write()
            return
        before = self.state
        if before is not None:
            self._history.append((before, self._since))
        self.state, self._since = state, tools.now()
        self._progress, self._verdict, self._reason = None, verdict, reason
        self._ending = ending
        queued = state is State.QUEUED
        drain = 0
        if before is None or state is State.HOLDING:
            self.published, self._drained_at_take = False, self._drained()
        elif before in IN_TURN and state not in IN_TURN:
            drain = self._drained() - self._drained_at_take
        text = transition_line(
            self._pr,
            before or "",
            state,
            self._since,
            verdict,
            self.kind if queued else None,
            self._draft if queued else None,
            drain,
            self.published if state is State.TESTING else None,
        )
        with contextlib.suppress(Exception):
            tools.logger(text)
        self._write()

    def _write(self) -> None:
        if self._line is None or self.state is None:
            return
        ending = self.state is State.VERDICT
        if self._record_down and not ending:
            return
        record = {
            "pr": self._pr,
            "host": self._host,
            "pid": os.getpid(),
            "state": self.state,
            "since": self._since,
            "history": [{"state": s, "since": t} for s, t in self._history],
            "progress": asdict(self._progress) if self._progress else None,
            "verdict": self._verdict,
            "reason": self._reason,
            "cause": self._ending.cause,
            "tags": list(self._ending.tags),
            "next": self._ending.next,
        }
        try:
            self._line("record", self._pr, json.dumps(record))
        except Exception as exc:
            rest = "its verdict goes" if ending else "its states until its verdict go"
            say(
                f"could not write PR #{self._pr}'s state record ({exc}); {rest} "
                "to syslog only"
            )
            self._record_down = True
            if ending:
                self._line = None
