"""A `cancelled` check-run holds the CI verdict at pending.

Two merges in quick succession cancel the first run, so that merge commit reads
`completed cancelled` forever. Read as a failure it pages on an ordinary push, and read as a pass
it ships an unverified commit.
"""

import pytest
from ci_verdict import CheckRun, ci_verdict

JOB = "prek (lint + validate + tests + secrets)"


@pytest.mark.parametrize(
    ("conclusion", "verdict"),
    [
        ("cancelled", "pending"),
        ("stale", "pending"),
        ("skipped_by_concurrency", "pending"),
        (None, "pending"),
        ("failure", "fail"),
    ],
)
def test_cancelled_is_declared_no_verdict(conclusion: str | None, verdict: str) -> None:
    # fact: CLAUDE.md#The procedure
    run = CheckRun(JOB, "completed", conclusion)
    assert ci_verdict([run], frozenset({JOB})) == verdict
