"""The hunt's worker processes finish every call, and end before they hold too much memory."""

import os
from collections import Counter

from bedroom.batches import CALLS_PER_JOB, in_workers


def _served(call: int) -> tuple[int, int]:
    return call, os.getpid()


def test_every_call_is_answered_and_no_worker_serves_more_than_its_share():
    calls = range(2 * CALLS_PER_JOB + 10)

    served = list(in_workers(1, _served, [(call,) for call in calls]))

    assert sorted(call for call, _ in served) == list(calls)
    assert max(Counter(worker for _, worker in served).values()) == CALLS_PER_JOB
