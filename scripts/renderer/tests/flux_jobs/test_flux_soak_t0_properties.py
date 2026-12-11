"""Which pods the soak judges when source-controller re-stamps `homelab`'s artifact past R's apply.

R applies at `_soak_world.T0`. The artifact's `lastUpdateTime` and the soak pod's creation are
each drawn at or after it, in either order, and an older soak pod in `flux-system` predates the
apply. Two authelia pods restart after their first Ready: one born at or after the earlier of
the two stamps, one born before R's apply but after the older soak pod. The property tests
run under the profile `tests/hypothesis_profiles.py` loads.

source-controller's `NewArtifact` Event dates the apply itself, before both stamps, unless
another revision's artifact was stored after it.
kube-state-metrics' last report of another revision for `homelab` dates it too, when no Event
survives.
"""

from hypothesis import given
from hypothesis import strategies as st

import flux_soak
import soak_stores
from _soak_world import (
    ARTIFACT,
    SCRAPE,
    SERVICES,
    T0,
    R,
    World,
    new_artifact,
    pod,
    restart,
)

OWN_POD = "soak-abc-x1"
INPUTS = flux_soak.Inputs(
    revision=R,
    services=SERVICES,
    stabilise_seconds=60,
    scrape_seconds=SCRAPE,
    wait_seconds=600,
    own_pod=OWN_POD,
)
_AFTER_APPLY = st.integers(min_value=0, max_value=600)
_GAP = st.integers(min_value=1, max_value=100)


def _judged(world: World, born: dict[str, float]) -> set[str]:
    """Which of the authelia pods in `born`, each restarting after its first Ready, fail R."""
    world.pods["authelia"] = []
    for name, at in born.items():
        app = pod("authelia", name, created=at, ready=at + 20)
        restart(app, at + 40)
        world.pods["authelia"].append(app)
    world.ready_samples = lambda p: [
        [at + 30, str(at + 20)] for at in [born.get(p["metadata"]["name"])] if at
    ]
    verdict = flux_soak.soak(world.reads(), INPUTS)
    return {name for name in born if any(name in why for _, why in verdict.failures)}


@given(_AFTER_APPLY, _AFTER_APPLY, _GAP, _GAP)
def test_the_soak_judges_only_the_pods_born_since_the_earlier_stamp(
    stamped, created, after, before
):
    world = World()
    world.now = T0 + 1300
    world.homelab_updated = T0 + stamped
    world.pods["flux-system"] = [
        pod("flux-system", "soak-old-x0", created=T0 - 500),
        pod("flux-system", OWN_POD, created=T0 + created),
    ]
    born = {
        "authelia-late": T0 + min(stamped, created) + after,
        "authelia-early": T0 - before,
    }
    assert _judged(world, born) == {"authelia-late"}


_OTHER_ARTIFACT = "prod@sha256:" + "1" * 64


@given(
    _AFTER_APPLY,
    _GAP,
    _GAP,
    _GAP,
    _AFTER_APPLY,
    st.sampled_from(["none", "before", "since"]),
)
def test_the_first_store_dates_t0_unless_another_revision_was_stored_since(
    born, stamped, created, before, folded, other
):
    world = World()
    world.now = T0 + 2000
    world.homelab_updated = T0 + born + stamped
    world.pods["flux-system"] = [
        pod("flux-system", OWN_POD, created=T0 + born + created)
    ]
    world.events = [new_artifact(ARTIFACT, T0, last=T0 + folded)]
    if other != "none":
        world.events.append(
            new_artifact(
                _OTHER_ARTIFACT,
                T0 - 900,
                last=T0 - before if other == "before" else T0 + 1,
            )
        )
    judged = _judged(
        world, {"authelia-stored": T0 + born, "authelia-early": T0 - before}
    )
    assert judged == ({"authelia-stored"} if other != "since" else set())


_THIRD_ARTIFACT = "prod@sha256:" + "2" * 64
_SCRAPE_OFFSET = st.integers(min_value=0, max_value=SCRAPE - 1)


@given(_AFTER_APPLY, _GAP, _GAP, _GAP, _SCRAPE_OFFSET)
def test_the_last_report_of_another_revision_dates_t0_when_no_event_survives(
    born, stamped, created, before, offset
):
    world = World()
    world.now = T0 + 2000
    world.homelab_updated = T0 + born + stamped
    world.pods["flux-system"] = [
        pod("flux-system", OWN_POD, created=T0 + born + created)
    ]
    world.stores = {
        _OTHER_ARTIFACT: [T0 - offset - SCRAPE, T0 - offset],
        ARTIFACT: [T0 - offset + SCRAPE],
    }
    judged = _judged(
        world,
        {"authelia-stored": T0 + born, "authelia-early": T0 - SCRAPE - before},
    )
    assert judged == {"authelia-stored"}


@st.composite
def _reports(draw) -> tuple[list, float | None]:
    """STORES over a range ending in a run of ARTIFACT, and the report that precedes the run.

    The runs revisit revisions, as a reset to `last-good` re-promotes an older digest, a
    report with no artifact lands anywhere, and the range may cut any prefix.
    """
    drawn = draw(
        st.lists(
            st.sampled_from([ARTIFACT, _OTHER_ARTIFACT, _THIRD_ARTIFACT]), max_size=5
        )
    ) + [ARTIFACT]
    runs = [r for i, r in enumerate(drawn) if i == 0 or r != drawn[i - 1]]
    reports = []
    for revision in runs:
        for _ in range(draw(st.integers(min_value=1, max_value=4))):
            reports.append((T0 + SCRAPE * len(reports), revision))
    kept = reports[draw(st.integers(min_value=0, max_value=len(reports) - 1)) :]
    previous = [at for at, named in kept if named != ARTIFACT]
    series: dict[str, list] = {}
    for at, named in kept:
        series.setdefault(named, []).append([at, "1"])
    result = [{"metric": {"revision": r}, "values": v} for r, v in series.items()]
    holes = draw(st.lists(st.integers(min_value=0, max_value=len(reports)), max_size=2))
    if holes:
        result.append(
            {
                "metric": {"ready": "Unknown"},
                "values": [[T0 + SCRAPE * h - 1, "1"] for h in holes],
            }
        )
    return result, previous[-1] if previous else None


@given(_reports())
def test_stored_after_is_the_report_before_the_last_run_or_none_once_cut(drawn):
    result, expected = drawn
    assert soak_stores.stored_after(result, ARTIFACT) == expected
