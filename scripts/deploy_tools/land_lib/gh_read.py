"""A read-only `gh` call retried through a transient failure before the landing refuses.

One GitHub GraphQL i/o timeout would otherwise refuse a landing, and the verdict `refused`
reads as a policy refusal rather than a network blip. `read` therefore retries a timeout, a
5xx or a dropped or refused connection after each wait in `BACKOFF_S`, three attempts in all. A
4xx, or any answer gh parsed, is GitHub saying no, so it fails at once.

A rate-limit 403 is the exception to that: it says nothing about the request, so `read` waits
until the quota resets and asks again, up to `gh_rate_limit.WAITS` times. The wait reads the
quota as it goes, so it ends at the reset (`lib.gh_rate_limit.wait_out`). A landing reads
through `Landing.read`, which gives the landing turn back for the length of that wait and
records its seconds in the reason (`turn_reason`).
"""

import re
import subprocess
from collections.abc import Callable
from functools import partial
from typing import TypeVar


from deploy_tools.land_lib.outcome import say
from lib import gh_rate_limit

T = TypeVar("T")

# The waits between attempts: three attempts in all.
BACKOFF_S = (5, 15)
# What gh prints for a read GitHub never answered: a timeout of its own, a 5xx, or a
# connection that dropped or never opened.
_TRANSIENT = re.compile(
    r"timed? ?out|HTTP 5\d\d|connection reset|connection refused|\bEOF\b"
    r"|error connecting to|dial tcp|unexpected end of JSON input",
    re.IGNORECASE,
)


class GhReadFailed(Exception):
    """A gh read that failed for good, with how many attempts it took to give up.

    Attributes:
        why: gh's stderr, or what stands in for it.
        attempts: how many attempts were made.
    """

    def __init__(self, why: str, attempts: int) -> None:
        self.why, self.attempts = why, attempts
        suffix = f" (after {attempts} attempts)" if attempts > 1 else ""
        super().__init__(f"{why}{suffix}")

    @property
    def passing(self) -> bool:
        """Whether the same read can succeed later: GitHub never answered, or refused its rate."""
        return is_transient(self.why) or gh_rate_limit.is_rate_limited(self.why)


def is_transient(why: str) -> bool:
    """Is this failed gh read worth retrying -- one GitHub never answered, not a 4xx answer?"""
    return bool(_TRANSIENT.search(why))


def turn_reason(wait: gh_rate_limit.Wait) -> str:
    """Why a landing gives its turn back for `wait`, completing "gave the landing turn back"."""
    if wait.quota:
        return f"to wait up to {wait.seconds}s for GitHub's {wait.quota} quota to reset"
    return f"to wait out GitHub's secondary rate limit for {wait.seconds}s"


def read(
    call: Callable[[], T],
    sleep: Callable[[float], None],
    label: str,
    wait_with: Callable[[Callable[[], None], str], None],
) -> T:
    """`call()`, retried on a transient gh failure; `GhReadFailed` once it is not worth another.

    A rate limit is waited out up to `gh_rate_limit.WAITS` times. `wait_with` runs each of
    those waits, which it is given as a call and the wait's `turn_reason`.

    Only gh's own failures are caught. Anything else `call` raises, such as the `ValueError`
    of an unparseable answer, propagates on the first attempt: gh answered, and asking again
    gets the same answer.
    """
    waited_out = 0
    for attempt, wait in enumerate((*BACKOFF_S, None), start=1):
        while True:
            try:
                return call()
            except subprocess.CalledProcessError as exc:
                why = (exc.stderr or "").strip()
            except subprocess.TimeoutExpired:
                why = "gh timed out"
            if (
                not gh_rate_limit.is_rate_limited(why)
                or waited_out >= gh_rate_limit.WAITS
            ):
                break
            waited_out += 1
            pause = gh_rate_limit.refusal_wait(why)
            wait_with(
                partial(
                    gh_rate_limit.wait_out,
                    pause,
                    sleep,
                    lambda line: say(f"{label} {line}"),
                ),
                turn_reason(pause),
            )
        if wait is None or not is_transient(why):
            raise GhReadFailed(why, attempt)
        say(f"{label} failed transiently ({why}); retrying in {wait}s")
        sleep(wait)
    raise AssertionError("unreachable: the last wait is None")
