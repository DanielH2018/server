"""The answer a cc-wait source gives: a state and a detail, typed until the print.

A source's `TERMINAL` maps each state that ends the wait to an exit code. cc-wait compares the
printed state with those keys as strings, so a misspelled terminal state leaves the wait open
until its budget ends. Each source declares its states as a `StrEnum`, keys `TERMINAL` by it,
and returns a `Reading` of it, so the type checker rejects the misspelling.

This module is stdlib-only: cc-wait runs its sources under `uv run --no-project`.
"""

import json
from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class Reading[S: StrEnum]:
    """One cc-wait reading: where the wait stands and why."""

    state: S
    detail: str

    def to_json(self) -> str:
        """The one line a source prints, `{"state": ..., "detail": ...}`."""
        return json.dumps({"state": self.state, "detail": self.detail})
