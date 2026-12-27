"""`n8n_update_streaks` refuses a reply with no `data` list and keeps the streaks it had."""

from copy import deepcopy
from datetime import datetime, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from verdicts.service import n8n_update_streaks

NOW = datetime(2026, 6, 8, 12, 0, tzinfo=timezone.utc)
WORKFLOWS = {"data": [{"id": "1", "name": "Prod Flow", "active": True}]}
EXECUTIONS = {
    "data": [{"id": "e1", "workflowId": "1", "stoppedAt": "2026-06-08T11:55:00Z"}]
}
NO_DATA = st.sampled_from([{}, {"data": None}, {"data": {}}, {"items": []}])


@given(
    replies=st.one_of(
        st.tuples(NO_DATA, st.just(EXECUTIONS)),
        st.tuples(st.just(WORKFLOWS), NO_DATA),
    ),
    streak=st.integers(min_value=0, max_value=10),
)
def test_a_reply_with_no_data_list_is_refused_and_keeps_the_streaks(replies, streak):
    workflows, executions = replies
    state = {"1": {"last_id": "e0", "streak": streak}}
    before = deepcopy(state)
    with pytest.raises(RuntimeError, match=r"n8n (workflows|executions) data"):
        n8n_update_streaks(workflows, executions, state, NOW, 7200)
    assert state == before
