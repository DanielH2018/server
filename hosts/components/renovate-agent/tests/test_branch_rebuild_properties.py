"""`judge` lets a retry start only on an open PR's new head with green CI and a passed soak."""

import json

import branch_rebuild
from ci_verdict import CI_GATE_NAME
from hypothesis import given
from hypothesis import strategies as st

OLD = "a" * 40
_gate = st.sampled_from(("SUCCESS", "FAILURE", "CANCELLED", ""))
_soak = st.sampled_from(("SUCCESS", "FAILURE", "PENDING"))
_heads = st.sampled_from((OLD, "b" * 40))
_states = st.sampled_from(("OPEN", "MERGED", "CLOSED"))


@given(
    state=_states,
    head=_heads,
    gates=st.lists(_gate, max_size=2),
    soaks=st.lists(_soak, max_size=2),
)
def test_a_retry_starts_only_on_a_new_head_that_passed(state, head, gates, soaks):
    rollup = [
        {
            "name": CI_GATE_NAME,
            "status": "COMPLETED" if g else "QUEUED",
            "conclusion": g,
        }
        for g in gates
    ] + [{"context": branch_rebuild.SOAK_CONTEXT, "state": s} for s in soaks]
    answer = {"state": state, "headRefOid": head, "statusCheckRollup": rollup}
    pull = branch_rebuild.PullState.parse(json.dumps(answer))

    ready = branch_rebuild.judge(pull, OLD) == (True, "")
    passed = set(gates) == {"SUCCESS"} and set(soaks) == {"SUCCESS"}
    assert ready == (state == "OPEN" and head != OLD and passed)


_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=5),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(
            st.sampled_from(("state", "headRefOid", "statusCheckRollup")), inner
        )
    ),
    max_leaves=8,
)


@given(answer=st.one_of(_json.map(json.dumps), st.text(max_size=20)))
def test_an_answer_of_another_shape_never_starts_a_retry(answer):
    """The runner reads a ValueError as unreadable; any other exception would lose the digest."""
    try:
        pull = branch_rebuild.PullState.parse(answer)
    except ValueError:
        pull = None
    assert branch_rebuild.judge(pull, OLD) != (True, "")
