"""Properties of `parse_conditions` over generated Kubernetes objects.

The object comes from the cluster, so any JSON mapping parses without raising. Conditions are
keyed by type in the order the object first lists each, and the first entry of a type wins.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_conditions_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from lib.k8s_conditions import ConditionStatus, parse_conditions

_KEYS = st.sampled_from(
    [
        "status",
        "conditions",
        "type",
        "reason",
        "message",
        "lastTransitionTime",
        "lastHeartbeatTime",
        "observedGeneration",
        "x",
    ]
)
_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=True),
    st.text(max_size=8),
    st.sampled_from(["True", "False", "Unknown", "Ready"]),
)
_JSON = st.recursive(
    _SCALARS,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        st.dictionaries(_KEYS, inner, max_size=5),
    ),
    max_leaves=25,
)

_TYPES = st.sampled_from(["Ready", "Available", "Progressing", ""])
_CONDITION = st.fixed_dictionaries(
    {"type": _TYPES, "status": st.sampled_from(["True", "False", "Unknown"])},
    optional={"message": st.text(max_size=8)},
)


_ITEMS = st.one_of(
    st.dictionaries(_KEYS, _JSON, max_size=5),
    st.builds(
        lambda conditions: {"status": {"conditions": conditions}},
        st.lists(
            st.one_of(_JSON, st.dictionaries(_KEYS, _JSON, max_size=5)), max_size=4
        ),
    ),
)


@given(item=_ITEMS)
def test_any_json_mapping_parses_without_raising(item):
    for condition in parse_conditions(item).values():
        assert isinstance(condition.status, ConditionStatus)


@given(entries=st.lists(_CONDITION, max_size=8))
def test_the_first_condition_of_each_type_wins_in_first_seen_order(entries):
    first: dict[str, dict] = {}
    for entry in entries:
        first.setdefault(entry["type"], entry)

    parsed = parse_conditions({"status": {"conditions": entries}})

    assert list(parsed) == list(first)
    for kind, entry in first.items():
        assert parsed[kind].status == entry["status"]
        assert parsed[kind].message == entry.get("message", "")
