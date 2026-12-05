"""A wall-clock limit on a block of code, for a call that sets no deadline of its own.

Typical usage example:

    with time_limit(40):
        answer = slow_network_call()

Run: uv run pytest scripts/lib/tests/utils/test_time_limit.py
"""

import contextlib
import signal
from collections.abc import Generator
from types import FrameType
from typing import Never


@contextlib.contextmanager
def time_limit(seconds: int) -> Generator[None]:
    """Raise `TimeoutError` inside the block once `seconds` have passed.

    The limit is `SIGALRM`, so it interrupts a blocking read or a `subprocess.run`, which
    kills its child. Off the main thread `signal.signal` refuses, and the block runs with no
    limit rather than not at all. The previous handler is restored on exit.
    """

    def fire(_signum: int, _frame: FrameType | None) -> Never:
        raise TimeoutError(f"took over {seconds}s")

    try:
        previous = signal.signal(signal.SIGALRM, fire)
    except ValueError:
        yield
        return
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
