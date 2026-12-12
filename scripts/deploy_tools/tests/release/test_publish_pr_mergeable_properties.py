"""`settled_view` returns GitHub's first decided `mergeable` answer within its read budget.

The oracle is read off the drawn answers: the first MERGEABLE or CONFLICTING among the first
`1 + MERGEABLE_REREADS` reads, else the last of those reads. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/release/test_publish_pr_mergeable_properties.py
"""

import json

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools import publish_pr
from _publish_pr_fakes import Recorder, cp

FAILED = None
ANSWERS = st.lists(
    st.sampled_from(["MERGEABLE", "CONFLICTING", "UNKNOWN", "", FAILED]),
    min_size=1,
    max_size=publish_pr.MERGEABLE_REREADS + 3,
)


def _read(answer: str | None):
    if answer is FAILED:
        return cp(1, err="HTTP 502")
    return cp(0, out=json.dumps({"mergeable": answer}))


@given(ANSWERS)
def test_settled_view_stops_at_the_first_decided_answer_within_its_budget(answers):
    rec = Recorder(
        {"gh pr view": [_read(a) for a in answers[1:]] or [_read(answers[-1])]}
    )
    first = publish_pr.pr_view(
        "41", Recorder({"gh pr view": _read(answers[0])}).tools()
    )

    view = publish_pr.settled_view("41", first, rec.tools())

    budget = answers[: 1 + publish_pr.MERGEABLE_REREADS]
    budget += [answers[-1]] * (1 + publish_pr.MERGEABLE_REREADS - len(budget))
    decided = [i for i, a in enumerate(budget) if a in publish_pr.MERGEABLE_SETTLED]
    last = decided[0] if decided else len(budget) - 1
    assert publish_pr.mergeable(view) == (budget[last] or "unread")
    assert len(rec.calls) == last
    assert len(rec.sleeps) == last
