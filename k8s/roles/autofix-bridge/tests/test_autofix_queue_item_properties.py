"""`QueueItem.from_record` over generated *arr queue records.

The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_autofix_queue_item_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

import autofix

_ids = st.integers(min_value=0, max_value=2**31)
_texts = st.text(max_size=20)
_message_groups = st.lists(st.lists(_texts, max_size=3), max_size=3)


@given(
    qid=_ids,
    download_id=st.none() | _texts,
    title=st.none() | _texts,
    status=st.none() | _texts,
    state=st.none() | _texts,
    groups=_message_groups,
    series_id=st.none() | _ids,
    movie_id=st.none() | _ids,
)
def test_a_well_formed_record_keeps_every_field(
    qid, download_id, title, status, state, groups, series_id, movie_id
):
    record = {
        "id": qid,
        "downloadId": download_id,
        "title": title,
        "trackedDownloadStatus": status,
        "trackedDownloadState": state,
        "statusMessages": [{"title": "t", "messages": g} for g in groups],
        "seriesId": series_id,
        "movieId": movie_id,
    }

    item = autofix.QueueItem.from_record(record)

    assert item == autofix.QueueItem(
        id=qid,
        download_id=download_id,
        title=title or "?",
        status=status,
        state=state,
        messages=tuple(m for g in groups for m in g),
        series_id=series_id,
        movie_id=movie_id,
    )
