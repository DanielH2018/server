"""The landings of a window, as their transition records hold them, for the replay simulator.

`transitions.py` writes one `event=land_transition` line at each state change, and syslog
carries it from both hosts into Loki. `landings` reads those lines back into one `Landing`
for each land.sh process, each holding the asks for the landing turn it made. `sim/simulator.py`
replays the asks through `queue_machine.schedule`.

What the replay takes as given, because no policy of the queue changes it:

- when each landing first asked for the turn, its ticket;
- how long it held the turn each time, from Holding to the state it left the turn for;
- whether it used the turn for a draft's CI run (Testing), which makes it stackable;
- how long it stayed out of the turn between two asks (Yielded, Rejoining);
- each own CI run outside the turn (OwnRun), at its recorded time.

A record names no PR's files, so the replay knows no landing's `Kind`.
"""

import itertools
import re
from dataclasses import dataclass, field

from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.transitions import EVENT

from lib import host_modules  # noqa: F401
from host_lib import parse_logfmt

# A syslog line under the transition writer's tag, from journald (`<host> landing-annotation[pid]:
# …`) or from Loki, whose line keeps the host but not the pid.
_LINE = re.compile(r"(?P<host>\S+) landing-annotation(?:\[\d+\])?: (?P<msg>.*)$")
# The states in which a landing holds the turn.
_IN_TURN = frozenset(
    {State.HOLDING, State.TESTING, State.SPLIT, State.PROVING, State.MERGING}
)


@dataclass(frozen=True)
class Transition:
    """One state change of one landing, as its record names it."""

    host: str
    pr: str
    before: str
    after: str
    at: float


@dataclass(frozen=True)
class Ask:
    """One wait for the landing turn and what the landing did with the turn after it.

    Attributes:
        asked: When the landing entered Queued, in epoch seconds.
        queued: The seconds it stood in Queued.
        gap: The seconds from the end of the ask before it to this one; 0 for the first.
        held: The seconds it held the turn, or None when it never took it.
        draft: Whether it stood with a draft a holder could stack: it ran the draft's CI in
            the turn, or a holder merged it.
        merged: Whether the ask ended with the PR merged, by this landing or by a holder.
        lead: The seconds from taking the turn to the start of its CI run in the turn.
        testing: The seconds that run took, in Testing; 0 when it ran none.
    """

    asked: float
    queued: float
    gap: float = 0.0
    held: float | None = None
    draft: bool = False
    merged: bool = False
    lead: float = 0.0
    testing: float = 0.0


@dataclass(frozen=True)
class Landing:
    """One land.sh process: its PR, its host, its asks in order and its own CI runs.

    Attributes:
        own_runs: Each OwnRun's start and end, in epoch seconds.
    """

    host: str
    pr: str
    asks: tuple[Ask, ...]
    own_runs: tuple[tuple[float, float], ...] = field(default=())


def transitions(lines: list[str]) -> list[Transition]:
    """Every transition line among `lines`, in the order of its `at`; other lines are skipped."""
    found = []
    for line in lines:
        m = _LINE.search(line.rstrip("\n"))
        if not m:
            continue
        fields = parse_logfmt(m["msg"])
        if fields.get("event") != EVENT:
            continue
        try:
            at = float(fields["at"])
        except KeyError, ValueError:
            continue
        found.append(
            Transition(
                m["host"],
                fields.get("pr", ""),
                fields.get("from", ""),
                fields.get("to", ""),
                at,
            )
        )
    found.sort(key=lambda t: t.at)
    return found


@dataclass
class _Open:
    """The ask a landing is in, while its transitions are read."""

    asked: float
    gap: float
    queued: float = 0.0
    taken: float = 0.0
    draft: bool = False
    lead: float = 0.0
    tested_from: float = 0.0
    testing: float = 0.0

    def close(self, held: float | None, merged: bool) -> Ask:
        return Ask(
            asked=self.asked,
            queued=self.queued,
            gap=self.gap,
            held=held,
            draft=self.draft or (held is None and merged),
            merged=merged,
            lead=self.lead,
            testing=self.testing,
        )


def _asks(steps: list[Transition]) -> tuple[Ask, ...]:
    """The asks a landing's transitions hold, up to the last one that finished."""
    asks: list[Ask] = []
    ended = 0.0
    ask: _Open | None = None
    for step in steps:
        if step.after == State.QUEUED:
            ask = _Open(step.at, step.at - ended if asks else 0.0)
            continue
        if ask is None:
            continue
        if step.before == State.QUEUED:
            ask.queued = step.at - ask.asked
            if step.after == State.HOLDING:
                ask.taken = step.at
                continue
            asks.append(ask.close(None, step.after == State.MERGED))
        else:
            if step.after == State.TESTING:
                if not ask.draft:
                    ask.draft, ask.lead = True, step.at - ask.taken
                ask.tested_from = step.at
            if step.before == State.TESTING:
                ask.testing += step.at - ask.tested_from
            if step.after in _IN_TURN or step.before not in _IN_TURN:
                continue
            asks.append(ask.close(step.at - ask.taken, step.after == State.MERGED))
        ended, ask = step.at, None
    return tuple(asks)


def landings(lines: list[str], since: float, until: float) -> list[Landing]:
    """The landings that started in [`since`, `until`), each with its finished asks.

    A landing starts at the transition with no `from`. One that continues a handed-off
    landing, from Resolving, made no ask and is left out with every other landing that made
    none and ran no CI of its own.
    """
    started: dict[tuple[str, str], list[Transition]] = {}
    runs: list[list[Transition]] = []
    for step in transitions(lines):
        key = (step.host, step.pr)
        if not step.before:
            if not since <= step.at < until:
                started.pop(key, None)
                continue
            started[key] = [step]
            runs.append(started[key])
        elif key in started:
            started[key].append(step)
    found = []
    for steps in runs:
        own = tuple(
            (step.at, after.at)
            for step, after in itertools.pairwise(steps)
            if step.after == State.OWN_RUN
        )
        asks = _asks(steps)
        if asks or own:
            found.append(Landing(steps[0].host, steps[0].pr, asks, own))
    return found
