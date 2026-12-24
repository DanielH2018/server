"""A landing refused for stale landing code is retried once the primary checkout has caught up.

It may meet a stale base in the same run too, in either order, and each cause gets one retry.

Run: uv run pytest hosts/components/renovate-agent/tests/test_checkout_wait.py
"""

import pytest
from _landing_world import (
    BEHIND,
    HOUR,
    LATER,
    NEW,
    OLD,
    SETTLED,
    STALE,
    World,
    carry,
)
from run_requests import STALE_BASE, STALE_CODE

BEHIND_AT_NEW = BEHIND.replace(OLD, NEW)
STALE_AT_NEW = STALE.replace(OLD, NEW)


@pytest.mark.parametrize("synced", [{}, {"synced_to": LATER}], ids=["at", "past"])
def test_a_pr_lands_once_the_checkout_carries_masters_landing_code(tmp_path, synced):
    world = World(verdicts=(BEHIND,), **synced)
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 71, 80]
    assert world.starts[1] >= world.synced_at, "the lander started on the old checkout"
    assert (logged[71]["done"], logged[71]["retried"]) == (True, [STALE_CODE])
    assert logged[71]["detail"] == f"retried after stale landing code: {SETTLED}"


@pytest.mark.parametrize(
    "refusals, causes",
    [
        ((BEHIND, STALE), [STALE_CODE, STALE_BASE]),
        ((STALE, BEHIND_AT_NEW), [STALE_BASE, STALE_CODE]),
    ],
    ids=["code-then-base", "base-then-code"],
)
def test_a_pr_may_use_one_retry_of_each_cause(tmp_path, refusals, causes):
    # The rebuild takes 600 s, so in the second order the checkout is still behind after it.
    world = World(verdicts=refusals, synced_at=900.0)
    _, logged = carry(tmp_path, world)
    assert (world.started, len(world.ticked)) == ([71, 71, 71, 80], 1)
    assert (logged[71]["done"], logged[71]["retried"]) == (True, causes)
    assert logged[71]["detail"].startswith(f"retried after {' and '.join(causes)}: ")


@pytest.mark.parametrize(
    "refusals, starts",
    [
        ((BEHIND, BEHIND), 2),
        ((BEHIND, STALE, BEHIND_AT_NEW), 3),
        ((BEHIND, STALE, STALE_AT_NEW), 3),
        ((STALE, BEHIND_AT_NEW, STALE_AT_NEW), 3),
        ((STALE, BEHIND_AT_NEW, BEHIND_AT_NEW), 3),
    ],
)
def test_a_second_refusal_for_a_used_cause_ends_the_prs_run(tmp_path, refusals, starts):
    world = World(verdicts=refusals)
    _, logged = carry(tmp_path, world)
    assert world.started == [71] * starts + [80]
    assert logged[71]["done"] is False
    assert logged[71]["detail"].endswith(refusals[-1])


@pytest.mark.parametrize(
    "change, says",
    [
        ({"synced_at": 9 * HOUR}, "after the run's 30 minutes of waiting for it"),
        ({"synced_at": 9 * HOUR, "parked": "dirty"}, "its sync refused (dirty)"),
        ({"readable": False}, "GitHub's answer is unreadable"),
    ],
)
def test_a_wait_that_cannot_repeat_the_landing_starts_none(tmp_path, change, says):
    world = World(verdicts=(BEHIND,), **change)
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 80]
    assert (logged[71]["done"], logged[71]["retried"]) == (False, [])
    detail = logged[71]["detail"]
    assert detail.startswith("refused for stale landing code and not retried: ")
    assert says in detail


@pytest.mark.parametrize(
    "change, says",
    [
        ({"head": NEW}, "its head moved from aaaaaaaa to bbbbbbbb"),
        ({"state": "CLOSED"}, "the PR is CLOSED"),
    ],
)
def test_a_pr_that_cannot_be_retried_leaves_the_wait_to_the_next(
    tmp_path, change, says
):
    world = World(verdicts=(BEHIND,), others=(BEHIND,), **change)
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 80, 80]
    assert world.starts[1] == 0.0, "the runner waited for a PR it could not retry"
    assert logged[71]["detail"].endswith(says)
    assert logged[80]["done"] is True


def test_a_retry_that_cannot_follow_a_first_one_names_both(tmp_path):
    world = World(verdicts=(STALE, BEHIND_AT_NEW), synced_at=9 * HOUR)
    _, logged = carry(tmp_path, world)
    assert logged[71]["retried"] == [STALE_BASE]
    assert logged[71]["detail"].startswith(
        "retried after a stale base, then refused for stale landing code and not retried: "
    )


def test_the_wait_ends_at_the_runs_deadline(tmp_path):
    world = World(verdicts=(BEHIND,), synced_at=HOUR)
    _, logged = carry(tmp_path, world, deadline=900.0)
    assert (world.started, world.now) == ([71], 900.0)
    assert logged[71]["detail"].endswith("after the run's deadline")


def test_a_second_pr_starts_at_once_when_the_checkout_has_caught_up(tmp_path):
    world = World(verdicts=(BEHIND,), others=(BEHIND,))
    _, logged = carry(tmp_path, world)
    assert world.started == [71, 71, 80, 80]
    assert world.starts[1] == world.starts[2] == world.starts[3]
    assert logged[80]["done"] is True


def test_a_second_pr_does_not_wait_again_for_a_checkout_that_never_moved(tmp_path):
    world = World(verdicts=(BEHIND,), others=(BEHIND,), synced_at=9 * HOUR)
    _, logged = carry(tmp_path, world)
    assert (world.started, world.now) == ([71, 80], world.starts[1])
    assert "without master's landing code from 22222222" in logged[80]["detail"]


def test_a_refresh_still_runs_for_a_pr_whose_branch_was_not_rebuilt(tmp_path):
    world = World(verdicts=(BEHIND, BEHIND))
    outcomes, _ = carry(tmp_path, world, refresh=True)
    assert len(world.ticked) == 1
    assert (outcomes[-1].action, outcomes[-1].done) == ("refresh", True)
