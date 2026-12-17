"""`prebuild_wall` over every set of prebuild kinds a leg can hold.

`pytest_shard.assign` charges a unit the growth of its shard's `prebuild_wall`, so the wall must
never fall as a kind is added. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_shard_prebuild_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.shard_prebuild import (
    FLEET_RENDER_WALL_SECONDS,
    K8S_RENDER_WALL_SECONDS,
    PUBLISHED_RENDER_WALL_SECONDS,
    prebuild_wall,
)

RENDER_WALLS = {
    "k8s": K8S_RENDER_WALL_SECONDS,
    "fleet": FLEET_RENDER_WALL_SECONDS,
    "published": PUBLISHED_RENDER_WALL_SECONDS,
}
_KINDS = st.frozensets(st.sampled_from([*RENDER_WALLS, "census"]))


@given(_KINDS, _KINDS)
def test_adding_a_kind_never_lowers_the_wall(kinds, more):
    assert prebuild_wall(kinds | more) >= prebuild_wall(kinds)


@given(_KINDS)
def test_a_leg_holding_several_renders_waits_longer_than_the_longest(kinds):
    renders = [RENDER_WALLS[k] for k in kinds if k in RENDER_WALLS]
    wall = prebuild_wall(kinds - {"census"})
    if len(renders) > 1:
        assert wall > max(renders)
    else:
        assert wall == sum(renders)
