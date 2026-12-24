"""A landing refused for a stale base is retried once, on a head Renovate rebuilt.

Run: uv run pytest hosts/components/renovate-agent/tests/test_branch_rebuild.py
"""

import pytest
from _landing_world import HOUR, NEW, OLD, SETTLED, STALE, World, carry, files, soak
from run_requests import STALE_BASE as BASE

UNSOAKED = "has no passed renovate/stability-days"
OTHER_UPDATE = "is not the update the session nominated"


def test_a_stale_pr_lands_on_the_head_renovate_rebuilt(tmp_path):
    world = World()
    _, logged = carry(tmp_path, world)
    assert (world.started, len(world.ticked)) == ([71, 71, 80], 1)
    assert world.now >= world.ci_at, "the second landing started before CI had finished"
    assert (logged[71]["done"], logged[71]["retried"]) == (True, [BASE])
    assert logged[71]["detail"] == f"retried after a stale base: {SETTLED}"
    assert logged[80]["retried"] == []


def test_a_pr_that_never_had_a_soak_status_lands_on_its_retry(tmp_path):
    world = World(old_soak=(), soak=())
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 71, 80]
    assert (logged[71]["done"], logged[71]["retried"]) == (True, [BASE])


def test_a_second_stale_refusal_is_not_retried_again(tmp_path):
    world = World(verdicts=(STALE, STALE.replace(OLD, NEW)))
    _, logged = carry(tmp_path, world)
    assert (world.started, len(world.ticked)) == ([71, 71, 80], 1)
    assert (logged[71]["done"], logged[71]["retried"]) == (False, [BASE])


def test_a_retry_that_fails_after_its_merge_stops_the_run(tmp_path):
    world = World(verdicts=(STALE, "VERDICT: unhealthy (PR #71)"))
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 71]
    assert "#71 stopped the run" in logged[80]["detail"]


@pytest.mark.parametrize(
    "change, says",
    [
        ({"pushed_at": 9 * HOUR}, "has not rebuilt the branch after 60 minutes"),
        ({"ci_at": 9 * HOUR}, "CI has not finished on the rebuilt head bbbbbbbb"),
        ({"ci": "failure"}, "CI failed on the rebuilt head bbbbbbbb"),
        ({"soak": ()}, UNSOAKED),
        ({"soak": (soak("pending"), soak("success"))}, UNSOAKED),
        ({"soak": (soak("success", "DanielClaudeBot"),)}, UNSOAKED),
        ({"old_soak": (), "soak": (soak("pending"),)}, UNSOAKED),
        ({"changed": files("1.3")}, OTHER_UPDATE),
        ({"changed": [*files("1.2"), {"filename": "b"}]}, OTHER_UPDATE),
        ({"state": "MERGED"}, "the PR is MERGED"),
        ({"readable": False}, "unreadable after 60 minutes"),
    ],
)
def test_a_rebuild_that_gives_no_landable_head_starts_no_second_landing(
    tmp_path, change, says
):
    world = World(**change)
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 80]
    assert (logged[71]["done"], logged[71]["retried"]) == (False, [BASE])
    assert logged[71]["detail"].startswith("retried after a stale base and refused: ")
    assert says in logged[71]["detail"]


def test_the_wait_ends_at_the_runs_deadline(tmp_path):
    world = World(ci_at=HOUR)
    _, logged = carry(tmp_path, world, deadline=900.0)
    assert (world.started, world.now) == ([71], 900.0)
    assert logged[71]["detail"].endswith("after the run's deadline")


def test_a_rebuild_the_script_refuses_is_not_a_retry(tmp_path):
    world = World(tick_rc=3)
    _, logged = carry(tmp_path, world)
    assert (world.started, world.now) == ([71, 80], 0.0)
    assert (logged[71]["done"], logged[71]["retried"]) == (False, [])
    assert "not retried: renovate_rebase.py exited 3" in logged[71]["detail"]


def test_a_refresh_request_does_not_rebuild_a_retried_branch_again(tmp_path):
    world = World(ci="failure")
    outcomes, _ = carry(tmp_path, world, refresh=True)
    assert len(world.ticked) == 1
    assert "already asked" in outcomes[-1].detail
