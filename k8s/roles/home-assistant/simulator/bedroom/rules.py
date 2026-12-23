"""What the bedroom promises, as rules over a played day.

A rule is a function from a `Trace` to the moments that broke it. Its docstring is the promise. It
judges what really happened: the bulbs' output and the person's place, not what Home Assistant
believes. `source` is where the promise is written down; `GUESSED` marks one that is not.

A behaviour the operator accepted is not a breach. Cut its time out of the rule, with the ruling's
place in a comment, as `promises.lights.an_empty_room_goes_dark` does.
"""

from dataclasses import dataclass

# Importing a module of promises registers them.
from bedroom.promises import alerts, house, lights  # noqa: F401
from bedroom.promises.book import RULES
from bedroom.trace import Trace


@dataclass(frozen=True)
class Breach:
    """One broken promise."""

    rule: str
    at: float
    what: str


def judge(trace: Trace, only: str | None = None) -> list[Breach]:
    """Every breach in the day, in order."""
    names = [only] if only else list(RULES)
    found = [
        Breach(name, at, what) for name in names for at, what in RULES[name](trace)
    ]
    return sorted(found, key=lambda b: b.at)
