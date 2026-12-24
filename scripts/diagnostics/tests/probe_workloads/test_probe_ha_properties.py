"""`ha verify-entities` over generated live states: which snapshot ids have a provider.

The oracle reads the drawn records: an id has a provider when Home Assistant lists it without
`restored: true`, whatever its state value is.
"""

from hypothesis import given
from hypothesis import strategies as st

from diagnostics.probe_lib import ha

IDS = ("light.a", "sensor.b", "timer.c", "switch.d")

_attributes = st.one_of(
    st.none(),
    st.fixed_dictionaries({}, optional={"restored": st.booleans(), "id": st.text()}),
)
_state = st.fixed_dictionaries(
    {"state": st.sampled_from(["on", "unknown", "unavailable"])},
    optional={"attributes": _attributes},
)
_live = st.dictionaries(st.sampled_from(IDS), _state)


@given(snapshot=st.sets(st.sampled_from(IDS)), live=_live)
def test_an_id_vanished_exactly_when_it_is_absent_or_restored(snapshot, live):
    states = [{"entity_id": entity, **state} for entity, state in live.items()]
    gone = ha.vanished_snapshot_entities(snapshot, ha.provided_entity_ids(states))
    assert gone == sorted(
        entity
        for entity in snapshot
        if entity not in live or (live[entity].get("attributes") or {}).get("restored")
    )
