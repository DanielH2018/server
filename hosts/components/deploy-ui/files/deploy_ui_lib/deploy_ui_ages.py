"""How long a landing usually spends in each state, measured from the landings in flight.

No reader keeps a state's expected length, so the daemon measures it. Each status read names
the states a live landing has passed and when it entered each. `Ages` keeps the length of every
passage once and answers a high percentile per state, which the page colours an in-state time
against. The samples live in memory, so a restarted daemon answers nothing for a state until
it has watched `MIN_SAMPLES` passages of it.
"""

import math
import threading
from collections import deque
from collections.abc import Iterable

from deploy_ui_lib.deploy_ui_states import Landing

KEPT = 50  # passages kept per state, newest last
MIN_SAMPLES = 5
PERCENTILE = 0.9
FLOOR_S = 60  # no state's usual length reads shorter, so a quick state is not coloured at once
_SEEN_KEPT = 4000


class Ages:
    """The lengths of the passages the daemon has watched, per state.

    Safe to call from several request threads.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._samples: dict[str, deque[float]] = {}
        self._seen: dict[tuple[str, str, float], None] = {}

    def observe(self, landings: Iterable[Landing]) -> None:
        """Records each passage in the landings' histories that was not recorded before."""
        with self._lock:
            for landing in landings:
                ends = [p.since for p in landing.history[1:]] + [landing.since]
                for passed, end in zip(landing.history, ends, strict=False):
                    key = (landing.pr, passed.state, passed.since)
                    if key in self._seen:
                        continue
                    self._seen[key] = None
                    if len(self._seen) > _SEEN_KEPT:
                        del self._seen[next(iter(self._seen))]
                    self._samples.setdefault(passed.state, deque(maxlen=KEPT)).append(
                        max(0.0, end - passed.since)
                    )

    def usual(self) -> dict[str, int]:
        """Each state's usual upper length in seconds, for the states watched often enough.

        Returns:
            The `PERCENTILE` of the state's kept passages, and never under `FLOOR_S`.
        """
        with self._lock:
            return {
                state: max(
                    FLOOR_S, round(sorted(kept)[math.ceil(PERCENTILE * len(kept)) - 1])
                )
                for state, kept in self._samples.items()
                if len(kept) >= MIN_SAMPLES
            }
