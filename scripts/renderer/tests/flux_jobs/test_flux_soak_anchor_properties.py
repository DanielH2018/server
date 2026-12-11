"""How `flux_soak.anchor` judges an artifact that is not R: no origin retries, another fails.

source-controller clears the artifact while it restarts, so every level of the path to the
origin key is drawn absent or null. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

import flux_soak
from _soak_world import R

_HOLE = st.sampled_from(["absent", "null"])
_OTHER_METADATA = st.dictionaries(
    st.text().filter(lambda key: key != flux_soak.ORIGIN_KEY), st.text(), max_size=3
)


@st.composite
def _no_origin(draw) -> dict:
    """A source whose path to the origin key is cut at one level, absent or null there."""
    path = ["status", "artifact", "metadata", flux_soak.ORIGIN_KEY]
    depth = draw(st.integers(min_value=1, max_value=len(path)))
    obj: dict = {} if draw(_HOLE) == "absent" else {path[depth - 1]: None}
    if depth == len(path):
        obj = {**draw(_OTHER_METADATA), **obj}
    for key in reversed(path[: depth - 1]):
        obj = {key: obj}
    return obj


@given(_no_origin())
def test_an_artifact_naming_no_origin_is_retried(source):
    with pytest.raises(flux_soak.TransientError):
        flux_soak.anchor(source, R)


@given(st.text().filter(lambda named: named != flux_soak.origin(R)))
def test_an_artifact_naming_another_origin_fails_at_once(named):
    source = {"status": {"artifact": {"metadata": {flux_soak.ORIGIN_KEY: named}}}}
    with pytest.raises(flux_soak.SoakError) as raised:
        flux_soak.anchor(source, R)
    assert not isinstance(raised.value, flux_soak.TransientError)
