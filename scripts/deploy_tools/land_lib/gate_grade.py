"""What a health gate's answer means for one landing: its verdict and its cause.

The gate says which tags failed. One fact about the PR decides how a failure reads: **what
the PR's diff reached.** The promotion's changed set also holds each tag that depends on one
the diff moved. A fault on such a tag still ends the landing `unhealthy`, because a broken
dependency breaks its dependents, but with a cause of its own.

Everything here is pure; `health_verdict.py` makes the reads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade_properties.py
"""

from collections.abc import Collection
from typing import NamedTuple

from deploy_tools.land_lib.health_gate import GateResult
from deploy_tools.land_lib.outcome import Cause, Verdict


class Grade(NamedTuple):
    """How the health verdict ends a landing, before what a hand still owes is counted.

    Attributes:
        verdict: `settled`, `unhealthy` or `deferred`.
        cause: the verdict's cause, or "".
    """

    verdict: Verdict
    cause: Cause | str = ""


def grade(result: GateResult, unreached: Collection[str]) -> Grade:
    """The verdict and cause `result` gives a landing.

    Args:
        result: the gate's answer.
        unreached: the gated tags proved to be outside the PR's diff.
    """
    if result.failures:
        outside = (
            all(f.tag in unreached for f in result.failures) and not result.unreadable
        )
        return Grade(Verdict.UNHEALTHY, Cause.OUTSIDE_DIFF if outside else "")
    if result.unreadable:
        return Grade(Verdict.DEFERRED, Cause.GATE_UNREADABLE)
    # An unsettled gate that names no failure graded nothing, such as a failed snapshot.
    return Grade(Verdict.SETTLED if result.settled else Verdict.UNHEALTHY)
