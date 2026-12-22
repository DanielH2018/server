"""What a health gate's answer means for one landing: its verdict, its cause and why.

The gate says which tags failed. Two facts about the PR decide what a failure means:

- **What the PR declared.** A PR that stops a workload on purpose carries one line per input the
  gate then reads as failing, in the message of any of its commits:

      Intended-Outage: <tag> <input>

  `<input>` is an alert's name or a probe's `instance`, as the failing tag's `PROBE-FAILING:`
  line prints it (`lib/failing_inputs.py`). The key is case-insensitive. A tag whose every
  failing input is declared does not fail the landing. A rollout that did not finish names no
  input, so no line covers it. A line counts only when the PR held it at its first landing
  attempt (`first_attempt.py`).
- **What the PR's diff reached.** The promotion's changed set also holds each tag that depends on
  one the diff moved. A fault on such a tag still ends the landing `unhealthy`, because a broken
  dependency breaks its dependents, but with a cause of its own.

Everything here is pure; `health_verdict.py` makes the reads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_gate_grade_properties.py
"""

import re
from collections.abc import Collection
from typing import NamedTuple

from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.land_lib.outcome import Cause, Verdict

KEY = "Intended-Outage"
_LINE = re.compile(
    rf"^{KEY}:[ \t]*(\S+)[ \t]+(\S+)[ \t]*$", re.IGNORECASE | re.MULTILINE
)


class Outage(NamedTuple):
    """One input of one tag that a PR declares it makes fail."""

    tag: str
    input: str


def declared(messages: str) -> frozenset[Outage]:
    """The outages every `Intended-Outage:` line in `messages` declares."""
    return frozenset(Outage(*found) for found in _LINE.findall(messages))


class Grade(NamedTuple):
    """How step 6 ends a landing, before what a hand still owes is counted.

    Attributes:
        verdict: `settled`, `intended-outage`, `unhealthy` or `deferred`.
        cause: the verdict's cause, or "".
        outages: the declared inputs that read as failing, sorted.
        undeclared: the failures no declaration covers whole.
    """

    verdict: Verdict
    cause: Cause | str = ""
    outages: tuple[Outage, ...] = ()
    undeclared: tuple[Failure, ...] = ()


def grade(
    result: GateResult, outages: Collection[Outage], unreached: Collection[str]
) -> Grade:
    """The verdict and cause `result` gives a landing.

    Args:
        result: the gate's answer.
        outages: the PR's declarations that count.
        unreached: the gated tags proved to be outside the PR's diff.
    """
    failing = {f: {Outage(f.tag, i) for i in f.inputs} for f in result.failures}
    undeclared = tuple(
        f for f, inputs in failing.items() if not inputs or not inputs <= set(outages)
    )
    if undeclared:
        # Every failure, so a dependent of a declared outage still counts against the PR.
        outside = all(f.tag in unreached for f in failing) and not result.unreadable
        cause = Cause.OUTSIDE_DIFF if outside else ""
        return Grade(Verdict.UNHEALTHY, cause, undeclared=undeclared)
    if result.stale:
        return Grade(Verdict.DEFERRED, Cause.GATE_STALE)
    if result.unreadable:
        return Grade(Verdict.DEFERRED, Cause.GATE_UNREADABLE)
    if failing:
        seen = tuple(sorted(set().union(*failing.values())))
        return Grade(Verdict.INTENDED_OUTAGE, outages=seen)
    # An unsettled gate that names no failure graded nothing, such as a failed snapshot.
    return Grade(Verdict.SETTLED if result.settled else Verdict.UNHEALTHY)
