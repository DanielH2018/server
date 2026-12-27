"""The `reset_to_last_good` dispatch: `promote.py reset-check`'s refusals and `reset-move`'s write.

`reset-check` runs against `World`'s fake forge. `reset-move` checks out nothing, so its rule
lives in the step text of `.github/workflows/promote.yml`, and each write test runs that step
under the fakes of `test_promote_settle.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_reset.py
"""

import pytest
from _promote_fakes import World, digest_of
from lib.exit_codes import FAILED, OK
from test_promote_settle import REPO_URL, _run, _step, jobs as jobs

from deploy_tools.promote_lib import reset

OWN_RUN = "4242"


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def _verified(world) -> tuple[str, str]:
    """`last-good` on c1 and `prod` on T, the tip, as after `tag` moved it; returns (c1, T)."""
    _, c1, _, t = world.commits
    world.publish(c1)
    world.publish(t)
    world.set_last_good(c1)
    world.set_prod(t)
    return c1, t


def _check(world) -> reset.Check:
    return reset.check(reset.live_reset_reads(world.clients()), OWN_RUN)


@pytest.mark.parametrize(
    ("hold", "fails", "named"),
    [
        ("none", False, "reads 'none'"),
        ("", False, "reads ''"),
        (None, False, "does not exist"),
        ("drill", True, "could not be read"),
    ],
    ids=["none", "empty", "missing", "a failed read"],
)
def test_the_reset_refuses_without_a_hold(world, hold, fails, named):
    """The red half is a guard that refuses only on an empty value: `none` passes it."""
    _verified(world)
    world.run.hold, world.run.hold_fails = hold, fails
    result = _check(world)
    assert result.verdict == "refused"
    assert named in result.reason


def test_the_reset_refuses_while_a_verification_is_in_flight(world):
    """The red half is a guard that checks only that a hold exists: `drill` passes it."""
    _, t = _verified(world)
    world.run.hold = "drill"
    world.transport.runs = [
        {"id": 7, "head_sha": t},
        {"id": int(OWN_RUN), "head_sha": world.commits[0]},
    ]
    result = _check(world)
    assert result.verdict == "refused"
    assert f"prod's commit {t}" in result.reason
    assert f"run 7 at {t[:8]}" in result.reason
    assert f"run {OWN_RUN}" not in result.reason
    assert "gh run cancel" in result.reason


def test_the_reset_proceeds_on_a_settled_hold_and_compares_digests(world):
    """The red half is a check that matches the SHA string alone: the second fixture."""
    _, t = _verified(world)
    world.run.hold = f"{t} stateful=bento-pdf"
    assert _check(world).verdict == "move"

    # The hold still names T, but `prod` names another digest than `sha-<T>`'s.
    world.transport.tags["prod"] = digest_of("moved-on")
    result = _check(world)
    assert result.verdict == "refused"
    assert "in flight" in result.reason


def test_the_check_exits_0_with_a_move_and_1_with_a_refusal(world, tmp_path, capsys):
    c1, t = _verified(world)
    world.run.hold = f"{t} unverified"
    output = tmp_path / "out"
    assert reset.report(_check(world), str(output)) == OK
    assert output.read_text() == (
        f"move=true\nprod={digest_of(t)}\nlast_good={digest_of(c1)}\n"
    )
    world.run.hold = "none"
    assert reset.report(_check(world), None) == FAILED


# reset-move: the compare-and-move

PROD = digest_of("t")
LAST_GOOD = digest_of("c1")
TAGGED = digest_of("u")


def _move(tmp_path, jobs, live: str):
    return _run(
        tmp_path,
        _step(jobs["reset-move"], "Move prod to last-good")["run"],
        PROD=PROD,
        LAST_GOOD=LAST_GOOD,
        FAKE_PROD_DIGEST=live,
    )


def test_the_write_moves_prod_while_it_names_the_digest_the_read_job_read(
    tmp_path, jobs
):
    result, moves = _move(tmp_path, jobs, PROD)
    assert result.returncode == 0, result.stderr
    assert moves == [f"flux tag artifact {REPO_URL}@{LAST_GOOD} --tag prod"]
    assert (tmp_path / "github_output").read_text() == "moved=true\n"


def test_the_write_moves_nothing_when_prod_changed_after_the_read(tmp_path, jobs):
    """The red half is a write that skips the compare: it moves `prod` off TAGGED."""
    result, moves = _move(tmp_path, jobs, TAGGED)
    assert (result.returncode, moves) == (1, [])
    assert PROD in result.stdout and TAGGED in result.stdout
