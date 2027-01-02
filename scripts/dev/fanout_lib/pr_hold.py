"""Why a fan-out PR is not landed unattended: the words a person reads, and the reason code.

Every check that can hold a PR returns a `Hold`, and every reader decides on `Hold.reason`. The
text is for a person, so rewording it changes no decision.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class Reason(StrEnum):
    """What a held PR waits for. `status.NEXT_STEP` has the step each one asks for."""

    LANDER_SURFACE = "lander-surface"
    OPERATOR_STEP = "operator-step"
    FINDINGS_REMAIN = "findings-remain"
    NEEDS_INPUT = "needs-input"
    HEAD_MOVED = "head-moved"
    CI_GATE = "ci-gate"
    REVIEW_INCOMPLETE = "review-incomplete"


@dataclass(frozen=True)
class Hold:
    """Why a PR is held. False when nothing holds it.

    Attributes:
        text: the sentence for a person, "" when nothing holds the PR.
        reason: what the PR waits for, or None for a hold that no reader tells from another.
    """

    text: str = ""
    reason: Reason | None = None

    def __bool__(self) -> bool:
        return bool(self.text)

    def __str__(self) -> str:
        return self.text

    @classmethod
    def parse(cls, value: object) -> Hold:
        """The hold a JSON value holds; a bare string or an unknown reason code has no reason."""
        if not isinstance(value, Mapping):
            return cls(str(value or ""))
        code = value.get("reason")
        known = code in Reason.__members__.values()
        return cls(str(value.get("text") or ""), Reason(str(code)) if known else None)


FREE = Hold()
