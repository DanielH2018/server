"""`is_candidate` over generated queue items carrying Sonarr's self-clearing title hold.

The seed and the example count come from `tests/hypothesis_profiles.py`.
"""

import importlib.util
import pathlib

from hypothesis import given
from hypothesis import strategies as st

SONARR_TITLE_HOLDS = (
    "Episode has a TBA title and recently aired",
    "Episode does not have a title and recently aired",
)

_SPEC = importlib.util.spec_from_file_location(
    "autofix", pathlib.Path(__file__).resolve().parent.parent / "files" / "autofix.py"
)
assert _SPEC and _SPEC.loader, "spec_from_file_location found no loader"
autofix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(autofix)

HOLD_MESSAGES = st.lists(
    st.sampled_from(SONARR_TITLE_HOLDS).map(lambda m: " " + m),
    min_size=1,
    max_size=3,
)
OTHER_REASONS = st.text(min_size=1, max_size=40).filter(
    lambda m: m.strip() not in SONARR_TITLE_HOLDS
)


def _item(status, state, messages):
    return autofix.QueueItem.from_record(
        {
            "id": 1,
            "downloadId": "d1",
            "title": "Series.S02E08.1080p",
            "trackedDownloadStatus": status,
            "trackedDownloadState": state,
            "statusMessages": [{"title": "x", "messages": messages}],
        }
    )


@given(status=st.sampled_from(["warning", None]), messages=HOLD_MESSAGES)
def test_an_import_blocked_title_hold_is_never_a_candidate(status, messages):
    item = _item(status, "importBlocked", messages)
    assert autofix.is_candidate(item, autofix.DANGEROUS_MSG_PATTERNS) is False


@given(
    messages=HOLD_MESSAGES,
    other=OTHER_REASONS,
    position=st.integers(min_value=0, max_value=3),
)
def test_a_title_hold_beside_any_other_reason_stays_a_candidate(
    messages, other, position
):
    mixed = messages[:position] + [other] + messages[position:]
    item = _item("warning", "importBlocked", mixed)
    assert autofix.is_candidate(item, autofix.DANGEROUS_MSG_PATTERNS) is True


@given(
    state=st.sampled_from(["importBlocked", "importFailed", "importPending"]),
    messages=HOLD_MESSAGES,
)
def test_an_error_status_stays_a_candidate_whatever_its_messages(state, messages):
    item = _item("error", state, messages)
    assert autofix.is_candidate(item, autofix.DANGEROUS_MSG_PATTERNS) is True
