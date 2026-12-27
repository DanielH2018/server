"""The grace `queue_warnings` gives Sonarr's self-clearing title hold.

The grace is 48h because `EpisodeTitleSpecification` stops applying the hold once the episode
aired more than 48 hours ago, so an item that still carries it later is stuck, not waiting.
"""

from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from verdicts.service import queue_warnings

SONARR_TITLE_HOLDS = (
    "Episode has a TBA title and recently aired",
    "Episode does not have a title and recently aired",
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
GRACE_H = 48.0

HOLD_MESSAGES = st.lists(
    st.sampled_from(SONARR_TITLE_HOLDS).map(lambda m: m + " "),
    min_size=1,
    max_size=3,
)
HELD_STATES = st.sampled_from(["importBlocked", "importPending"])
HELD_STATUSES = st.sampled_from(["warning", None])
OTHER_REASONS = st.text(min_size=1, max_size=40).filter(
    lambda m: m.strip() not in SONARR_TITLE_HOLDS
)


def _item(state, status, messages, age_h):
    return {
        "title": "Series.S02E08.1080p",
        "trackedDownloadStatus": status,
        "trackedDownloadState": state,
        "added": (NOW - timedelta(hours=age_h)).isoformat(),
        "statusMessages": [{"title": "x", "messages": messages}],
    }


@given(
    state=HELD_STATES,
    status=HELD_STATUSES,
    messages=HOLD_MESSAGES,
    age_h=st.floats(min_value=0, max_value=GRACE_H - 0.01),
)
def test_a_title_hold_inside_the_grace_is_held_in_either_state(
    state, status, messages, age_h
):
    queue = {"totalRecords": 1, "records": [_item(state, status, messages, age_h)]}
    assert queue_warnings(queue, "Sonarr", NOW, GRACE_H) == []


@given(
    state=HELD_STATES,
    status=HELD_STATUSES,
    messages=HOLD_MESSAGES,
    age_h=st.floats(min_value=GRACE_H, max_value=24 * 365),
)
def test_a_title_hold_past_the_grace_is_flagged(state, status, messages, age_h):
    queue = {"totalRecords": 1, "records": [_item(state, status, messages, age_h)]}
    assert len(queue_warnings(queue, "Sonarr", NOW, GRACE_H)) == 1


@given(
    state=HELD_STATES,
    messages=HOLD_MESSAGES,
    other=OTHER_REASONS,
    position=st.integers(min_value=0, max_value=3),
    age_h=st.floats(min_value=0, max_value=GRACE_H - 0.01),
)
def test_a_title_hold_beside_any_other_reason_is_flagged(
    state, messages, other, position, age_h
):
    mixed = messages[:position] + [other] + messages[position:]
    queue = {"totalRecords": 1, "records": [_item(state, "warning", mixed, age_h)]}
    assert len(queue_warnings(queue, "Sonarr", NOW, GRACE_H)) == 1


def _flagged_inside_the_grace(item: dict) -> bool:
    queue = {"totalRecords": 1, "records": [item]}
    return len(queue_warnings(queue, "Sonarr", NOW, GRACE_H)) == 1


def test_queue_warnings_tba_with_import_failed_still_flagged():
    item = _item("importFailed", "warning", [SONARR_TITLE_HOLDS[0]], 7)
    assert _flagged_inside_the_grace(item)


def test_queue_warnings_tba_without_added_timestamp_is_flagged():
    # No clock means no grace: a missing timestamp must not buy an item silence.
    item = _item("importPending", "warning", [SONARR_TITLE_HOLDS[0]], 7)
    del item["added"]
    assert _flagged_inside_the_grace(item)
