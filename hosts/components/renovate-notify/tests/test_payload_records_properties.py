"""Properties of `Pull.from_rest` and `Issue.from_rest`, the one read of each GitHub payload.

Each payload draws every field as absent, null, the wrong JSON type or well-formed. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest hosts/components/renovate-notify/tests/test_payload_records_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from notify_logic import Issue, Pull

_json = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=5),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(st.text(max_size=5), inner, max_size=3)
    ),
    max_leaves=6,
)
_absent = object()


def _field(good: st.SearchStrategy) -> st.SearchStrategy:
    return st.one_of(st.just(_absent), _json, good)


def _payload(**fields: st.SearchStrategy) -> st.SearchStrategy:
    return st.fixed_dictionaries({k: _field(v) for k, v in fields.items()}).map(
        lambda d: {k: v for k, v in d.items() if v is not _absent}
    )


_account = st.fixed_dictionaries({"login": st.sampled_from(["renovate[bot]", "x"])})
_pull = _payload(
    number=st.integers(1, 10_000),
    head=_payload(ref=st.text(max_size=10), sha=st.text(max_size=10)),
    base=_payload(ref=st.text(max_size=10)),
    user=_account,
    title=st.text(max_size=10),
    html_url=st.text(max_size=10),
    body=st.text(max_size=10),
    created_at=st.text(max_size=10),
    closed_at=st.text(max_size=10),
    merged_at=st.text(max_size=10),
)
_issue = _payload(
    title=st.text(max_size=10),
    user=_account,
    pull_request=_payload(url=st.text(max_size=5)),
    updated_at=st.text(max_size=10),
    body=st.text(max_size=10),
)


def _well_formed(payload) -> bool:
    head = payload.get("head")
    return (
        type(payload.get("number")) is int
        and isinstance(head, dict)
        and isinstance(head.get("ref"), str)
        and isinstance(head.get("sha"), str)
    )


@given(_pull.filter(lambda p: not _well_formed(p)))
def test_a_pull_missing_a_required_field_raises_value_error(payload):
    with pytest.raises(ValueError, match=r"pull #|head branch"):
        Pull.from_rest(payload)


_required = st.fixed_dictionaries(
    {
        "number": st.integers(1, 10_000),
        "head": st.fixed_dictionaries(
            {"ref": st.text(max_size=10), "sha": st.text(max_size=10)}
        ),
    }
)


@given(st.tuples(_pull, _required).map(lambda t: {**t[0], **t[1]}))
def test_a_well_formed_pull_parses_with_string_fields(payload):
    pull = Pull.from_rest(payload)
    head = payload["head"]
    assert pull.identity.number == payload["number"]
    assert (pull.identity.head_ref, pull.head_sha) == (head["ref"], head["sha"])
    assert all(
        isinstance(v, str)
        for v in (pull.base_ref, pull.title, pull.url, pull.body, pull.closed_at)
    )
    assert pull.base_ref


@given(_issue)
def test_an_issue_always_parses_with_string_fields(payload):
    issue = Issue.from_rest(payload)
    assert all(isinstance(v, str) for v in (issue.title, issue.updated_at, issue.body))
    assert issue.author in (None, "renovate[bot]", "x")
    body = payload.get("body")
    assert issue.body == (body if isinstance(body, str) else "")
