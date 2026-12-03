"""How long a landing usually spends in each state, measured from the status read.

No reader keeps a state's expected length, so the daemon measures it. `land.sh --status` names
every state a landing passed and when it entered each, for the live landings and for each one
that ended within the records' window. `usual` takes the length of every passage in one read
and answers a high percentile per state, which the page colours an in-state time against. It
keeps nothing between reads, so a restarted daemon answers the same.
"""

import math
from collections.abc import Iterable
from itertools import pairwise

from deploy_ui_lib.deploy_ui_states import Ended, Landing

KEPT = 50  # the newest passages of a state that count
MIN_SAMPLES = 5
PERCENTILE = 0.9
FLOOR_S = 60  # no state's usual length reads shorter, so a quick state is not coloured at once


def usual(ended: Iterable[Ended], landings: Iterable[Landing]) -> dict[str, int]:
    """Each state's usual upper length in seconds, for the states passed often enough.

    Args:
        ended: the landings that named a verdict, each with the states it passed.
        landings: the live landings. A live landing's own state is still open, so only the
            states before it count.

    Returns:
        The `PERCENTILE` of the newest `KEPT` passages of each state with `MIN_SAMPLES` or
        more, and never under `FLOOR_S`.
    """
    passages: dict[str, list[tuple[float, float]]] = {}
    paths = [(*e.history, (e.state, e.since)) for e in ended]
    paths += [
        (*((p.state, p.since) for p in ln.history), (ln.state, ln.since))
        for ln in landings
    ]
    for path in paths:
        for (state, began), (_, left) in pairwise(path):
            passages.setdefault(state, []).append((began, max(0.0, left - began)))
    found = {}
    for state, seen in passages.items():
        if len(seen) < MIN_SAMPLES:
            continue
        lengths = sorted(length for _, length in sorted(seen)[-KEPT:])
        found[state] = max(
            FLOOR_S, round(lengths[math.ceil(PERCENTILE * len(lengths)) - 1])
        )
    return found
