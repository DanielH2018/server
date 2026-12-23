"""Runs a hunt's work in worker processes that end, so their memory comes back."""

import multiprocessing
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from itertools import batched

CALLS_PER_JOB = 25


def in_workers[T](
    jobs: int, run: Callable[..., T], calls: Iterable[tuple[object, ...]]
) -> Iterator[T]:
    """Yield `run(*call)` for each call as it finishes, `jobs` at a time.

    Each batch of `CALLS_PER_JOB` calls per job gets a pool of its own. `max_tasks_per_child` is no
    substitute: on Python 3.14.6 no worker replaces the one that leaves, and the pool hangs.
    """
    spawn = multiprocessing.get_context("spawn")
    for batch in batched(calls, CALLS_PER_JOB * jobs, strict=False):
        with ProcessPoolExecutor(jobs, mp_context=spawn) as pool:
            for done in as_completed([pool.submit(run, *call) for call in batch]):
                yield done.result()
