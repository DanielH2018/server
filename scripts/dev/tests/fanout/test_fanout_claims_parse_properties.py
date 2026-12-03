"""`parse_batches` over generated `--batch` specs.

An issue in two different specs is refused whatever else the list holds, and a spec given twice
is placed once. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_claims_parse_properties.py
"""

from itertools import pairwise

from hypothesis import assume, given
from hypothesis import strategies as st

from dev.fanout_lib.claims import parse_batches

_ISSUES = st.integers(1, 40)


def _spec(numbers: list[int]) -> str:
    return ",".join(str(n) for n in numbers)


@st.composite
def _disjoint_specs(draw) -> list[list[int]]:
    """Specs that share no issue, as the issue numbers of each."""
    pool = draw(st.lists(_ISSUES, min_size=1, max_size=12, unique=True))
    cuts = sorted(draw(st.sets(st.integers(1, len(pool)), max_size=4)) | {len(pool)})
    return [pool[start:end] for start, end in pairwise([0, *cuts]) if start < end]


@given(
    shared=_ISSUES,
    left=st.lists(_ISSUES, max_size=4, unique=True),
    right=st.lists(_ISSUES, max_size=4, unique=True),
    others=_disjoint_specs(),
    data=st.data(),
)
def test_an_issue_in_two_different_specs_is_refused(
    shared: int,
    left: list[int],
    right: list[int],
    others: list[list[int]],
    data: st.DataObject,
):
    first = _spec([shared, *(n for n in left if n != shared)])
    second = _spec([*(n for n in right if n != shared), shared])
    assume(first != second)
    specs = [first, second, *(_spec(numbers) for numbers in others)]
    specs = data.draw(st.permutations(specs))
    assert parse_batches(specs) is None


@given(groups=_disjoint_specs(), data=st.data())
def test_a_spec_given_twice_is_placed_once(
    groups: list[list[int]], data: st.DataObject
):
    specs = [_spec(numbers) for numbers in groups]
    repeated = data.draw(
        st.permutations(specs + data.draw(st.lists(st.sampled_from(specs))))
    )
    assert parse_batches(repeated) == {
        spec.replace(",", "-"): numbers
        for spec, numbers in zip(specs, groups, strict=True)
    }
