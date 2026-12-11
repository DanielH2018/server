"""How `flux_soak.anchor` reads `homelab`'s artifact: R gives T0, no origin retries, another fails.

source-controller clears the artifact while it restarts, so every level of the path to the
origin key is drawn absent or null. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.
"""

from datetime import UTC

import pytest
from hypothesis import given
from hypothesis import strategies as st

import flux_soak
from _soak_world import R, iso

_ORIGIN = flux_soak.origin(R)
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


def _artifact(named: str, updated: float) -> dict:
    return {
        "status": {
            "artifact": {
                "metadata": {flux_soak.ORIGIN_KEY: named},
                "lastUpdateTime": iso(updated),
            }
        }
    }


_UPDATED = st.datetimes(timezones=st.just(UTC)).map(lambda at: at.timestamp())


@given(_no_origin())
def test_an_artifact_naming_no_origin_is_retried(source):
    with pytest.raises(flux_soak.TransientError):
        flux_soak.anchor(source, R)


@given(st.text().filter(lambda named: named != _ORIGIN), _UPDATED)
def test_an_artifact_naming_another_origin_fails_at_once(named, updated):
    with pytest.raises(flux_soak.SoakError) as raised:
        flux_soak.anchor(_artifact(named, updated), R)
    assert not isinstance(raised.value, flux_soak.TransientError)


@given(_UPDATED)
def test_an_artifact_naming_r_anchors_t0_at_its_last_update(updated):
    assert flux_soak.anchor(_artifact(_ORIGIN, updated), R) == updated
