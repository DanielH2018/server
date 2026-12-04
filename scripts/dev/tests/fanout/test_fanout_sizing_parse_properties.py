"""`parse_sizes` over generated `--size BATCH=RUNG` specs.

A spec that names a batch the launch does not hold, or a rung the ladder does not have, makes the
result an error string wherever it stands in the list. A success holds exactly the batches its
specs name, all of them batches of the launch. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_sizing_parse_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib.sizing import LADDER, by_name, parse_sizes

_RUNG_NAMES = [rung.name for rung in LADDER]
_BATCHES = st.lists(
    st.lists(st.integers(1, 99), min_size=1, max_size=3, unique=True).map(
        lambda numbers: "-".join(str(n) for n in numbers)
    ),
    min_size=1,
    max_size=4,
    unique=True,
)
_UNKNOWN_BATCH = st.integers(100, 199).map(str)
_NOT_A_RUNG = st.text(alphabet="abcxyz-=,0123456789", max_size=12).filter(
    lambda text: text not in _RUNG_NAMES
)


def _spec(batch: str, rung: str) -> str:
    return f"{batch.replace('-', ',')}={rung}"


@st.composite
def _good_specs(draw, batches: list[str]) -> list[tuple[str, str]]:
    return draw(
        st.lists(
            st.tuples(st.sampled_from(batches), st.sampled_from(_RUNG_NAMES)),
            max_size=5,
        )
    )


@given(batches=_BATCHES, data=st.data())
def test_an_unknown_batch_or_rung_in_any_position_is_an_error_string(
    batches: list[str], data: st.DataObject
):
    good = [_spec(*pair) for pair in data.draw(_good_specs(batches))]
    bad = data.draw(
        st.one_of(
            st.tuples(_UNKNOWN_BATCH, st.sampled_from(_RUNG_NAMES)),
            st.tuples(st.sampled_from(batches), _NOT_A_RUNG),
        )
    )
    at = data.draw(st.integers(0, len(good)))
    specs = [*good[:at], _spec(*bad), *good[at:]]
    assert isinstance(parse_sizes(specs, batches), str)


@given(batches=_BATCHES, data=st.data())
def test_a_success_holds_exactly_the_batches_its_specs_name(
    batches: list[str], data: st.DataObject
):
    pairs = data.draw(_good_specs(batches))
    result = parse_sizes([_spec(*pair) for pair in pairs], batches)
    assert isinstance(result, dict)
    assert set(result) <= set(batches)
    assert result == {batch: by_name(rung) for batch, rung in pairs}
