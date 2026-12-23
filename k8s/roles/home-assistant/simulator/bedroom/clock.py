"""Virtual time for a Home Assistant that runs in this process.

`VirtualLoop` is an asyncio loop whose clock stands still while work is ready and jumps to the next
timer when nothing is. `time_machine` moves `time.time()` and `datetime.now()` with it, so every
clock Home Assistant reads agrees. A simulated day takes as long as its work, not 24 hours.
"""

import asyncio
import math
import selectors
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import time_machine


EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LATE_BY = 100  # microseconds
STUCK_AFTER = 100_000  # turns of the loop with no jump


class Clock:
    """The one source of time, in epoch seconds. Use it as a context manager."""

    def __init__(self, start: datetime):
        self.now = start.timestamp()
        self._travel = time_machine.travel(start, tick=False)

    def __enter__(self) -> "Clock":
        self._traveller = self._travel.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._travel.stop()

    def jump(self, to: float) -> None:
        """Move to `to`; a time already past is ignored."""
        if to <= self.now:
            return
        # Real timers fire a little late. One that fires early by less than a float can hold re-arms
        # itself for ever, because no time passes here while it does.
        landing = EPOCH + timedelta(microseconds=math.floor(to * 1e6) + LATE_BY)
        self._traveller.move_to(landing)
        self.now = time.time()


class _JumpingSelector(selectors.DefaultSelector):
    """Turns the loop's wait for its next timer into a jump."""

    def __init__(self, clock: Clock):
        super().__init__()
        self._clock = clock
        self.next_timer: Callable[[], float | None] = lambda: None
        self._turns = 0

    def select(self, timeout: float | None = None) -> list[Any]:
        if timeout is None:
            raise RuntimeError(
                "the simulated home is idle and has no timer to wait for"
            )
        if timeout > 0 and (due := self.next_timer()) is not None:
            self._clock.jump(due)
            self._turns = 0
        self._turns += 1
        if self._turns > STUCK_AFTER:
            raise RuntimeError(
                f"time stopped at {self._clock.now}: something never yields"
            )
        return super().select(0)


class VirtualLoop(asyncio.SelectorEventLoop):
    """An event loop on a `Clock`, which runs executor jobs inline so none outlives a jump."""

    def __init__(self, clock: Clock):
        self._clock = clock
        selector = _JumpingSelector(clock)
        super().__init__(selector)
        self._clock_resolution = math.ulp(clock.now)
        selector.next_timer = self._next_timer

    def _next_timer(self) -> float | None:
        # asyncio publishes no reader for its timer heap.
        scheduled = self._scheduled  # ty: ignore[missing-attribute]  # pyright: ignore[reportAttributeAccessIssue]
        return scheduled[0].when() if scheduled else None

    def time(self) -> float:
        return self._clock.now

    def run_in_executor(self, executor, func, *args) -> asyncio.Future:
        del executor  # every job runs here, at once
        done = self.create_future()
        try:
            done.set_result(func(*args))
        except Exception as error:
            done.set_exception(error)
        return done
