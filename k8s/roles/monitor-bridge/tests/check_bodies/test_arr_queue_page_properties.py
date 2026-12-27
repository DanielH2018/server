"""`queue_warnings` judges a full *arr queue page and refuses any other reply.

The rule is `bridge.common.full_records`, which autofix-bridge reads its queues through too.
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from verdicts.service import queue_warnings

COUNTS = st.integers(min_value=0, max_value=20)
NOT_A_LIST = st.none() | st.integers() | st.text() | st.just({})
NOT_A_COUNT = st.none() | st.text() | st.just([])


def _records(count):
    return [{"title": str(n), "trackedDownloadStatus": "warning"} for n in range(count)]


@given(count=COUNTS)
def test_every_record_of_a_full_page_is_judged(count):
    page = {"totalRecords": count, "records": _records(count)}
    assert len(queue_warnings(page, "Sonarr")) == count


@given(count=COUNTS, missing=st.integers(min_value=1, max_value=1000))
def test_a_page_short_of_its_total_is_refused(count, missing):
    page = {"totalRecords": count + missing, "records": _records(count)}
    with pytest.raises(ValueError, match="Sonarr's queue holds"):
        queue_warnings(page, "Sonarr")


@given(
    reply=st.one_of(
        NOT_A_LIST,
        st.fixed_dictionaries(
            {"totalRecords": COUNTS}, optional={"records": NOT_A_LIST}
        ),
        st.fixed_dictionaries(
            {"records": COUNTS.map(_records)}, optional={"totalRecords": NOT_A_COUNT}
        ),
    )
)
def test_a_reply_that_is_not_a_page_is_refused(reply):
    with pytest.raises(ValueError, match="Sonarr's queue answered no page"):
        queue_warnings(reply, "Sonarr")
