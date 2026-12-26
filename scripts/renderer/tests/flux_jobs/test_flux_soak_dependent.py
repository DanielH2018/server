"""Whether a dependent that keeps failing holds the soak's wait for Ready at R.

R changes authelia. `authelia-verify` is in the changed set through its `dependsOn` chain alone, and
it never reads Ready. `homelab` moved from the base to R at T0.
"""

import pytest

import flux_soak
from _soak_world import ARTIFACT, BASE_ARTIFACT, SCRAPE, T0, World, kustomization, run

DEPENDENT = "authelia-verify"
ADVISORY = (
    f"soak: advisory: Kustomization {DEPENDENT} is not Ready, and was failing before R"
)


@pytest.fixture
def world():
    world = World()
    world.kustomizations = [
        kustomization("authelia"),
        kustomization(DEPENDENT, ready=False, depends=["authelia"]),
        kustomization("sonarr"),
        kustomization("homelab"),
    ]
    world.stores = {BASE_ARTIFACT: [T0 - 600, T0], ARTIFACT: [T0 + SCRAPE]}
    world.readiness = {
        DEPENDENT: [(T0 - 3600, "True"), (T0 - 2600, "False"), (T0, "Unknown")]
    }
    return world


def test_a_dependent_failing_before_r_is_reported_and_not_waited_for(
    world, tmp_path, capsys
):
    started = world.now
    assert run(world, tmp_path) == (0, "")
    assert ADVISORY in capsys.readouterr().err
    assert world.now - started <= flux_soak.SCRAPE_AND_EVAL_SECONDS


def _was_ready(world):
    world.readiness[DEPENDENT].insert(2, (T0 - SCRAPE, "True"))


def _queued_behind_the_revision_before(world):
    world.readiness[DEPENDENT] = [
        (T0 - 3600, "True"),
        (T0 - 2 * SCRAPE, "True"),
        (T0 - SCRAPE, "False"),
        (T0, "False"),
    ]


def _never_reported(world):
    world.readiness = {}


def _broken_by_a_revision_that_never_passed(world):
    world.stores = {
        BASE_ARTIFACT: [T0 - 2900],
        "prod@sha256:" + "3" * 64: [T0 - 2800, T0],
        ARTIFACT: [T0 + SCRAPE],
    }


def _base_never_reported(world):
    del world.stores[BASE_ARTIFACT]


@pytest.mark.parametrize(
    "arrange",
    [
        _was_ready,
        _queued_behind_the_revision_before,
        _never_reported,
        _broken_by_a_revision_that_never_passed,
        _base_never_reported,
    ],
)
def test_a_dependent_not_known_to_fail_before_r_fails_the_soak(
    world, tmp_path, arrange
):
    arrange(world)
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert f"not Ready at R by the deadline: {DEPENDENT}" in message


def test_a_name_r_changed_itself_fails_the_soak_though_it_was_failing_before(
    world, tmp_path
):
    world.kustomizations[0] = kustomization("authelia", ready=False)
    world.readiness["authelia"] = [(T0 - 2600, "False")]
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "not Ready at R by the deadline: authelia" in message
