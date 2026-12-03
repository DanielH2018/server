"""`QueueItem.from_record` over generated *arr queue records.

A well-formed record keeps every field the decisions read. A record of any other JSON shape
raises ValueError, which `cycle_verdict` turns into a DOWN, and never another exception. The
seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest k8s/roles/autofix-bridge/tests/test_autofix_queue_item_properties.py
"""

import importlib.util
import pathlib

import pytest
from hypothesis import given
from hypothesis import strategies as st

_SPEC = importlib.util.spec_from_file_location(
    "autofix", pathlib.Path(__file__).resolve().parent.parent / "files" / "autofix.py"
)
assert _SPEC and _SPEC.loader, "spec_from_file_location found no loader"
autofix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(autofix)

_ids = st.integers(min_value=0, max_value=2**31)
_texts = st.text(max_size=20)
_message_groups = st.lists(st.lists(_texts, max_size=3), max_size=3)

_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | _texts,
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(_texts, inner, max_size=3)
    ),
    max_leaves=8,
)
_FIELDS = [
    "id",
    "downloadId",
    "title",
    "trackedDownloadStatus",
    "trackedDownloadState",
    "statusMessages",
    "seriesId",
    "movieId",
]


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


@given(
    record=st.fixed_dictionaries({"id": _ids}, optional={f: _json for f in _FIELDS[1:]})
    | _json
)
def test_any_other_shape_parses_or_raises_value_error(record):
    try:
        item = autofix.QueueItem.from_record(record)
    except ValueError:
        return
    assert isinstance(item.id, int) and not isinstance(item.id, bool)
    assert all(isinstance(m, str) for m in item.messages)


@pytest.mark.parametrize("field", ["id", "seriesId", "movieId"])
def test_a_boolean_id_is_not_an_integer(field):
    record = {"id": 1, field: True}
    with pytest.raises(ValueError, match="not an integer"):
        autofix.QueueItem.from_record(record)
