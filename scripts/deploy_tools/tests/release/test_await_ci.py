#!/usr/bin/env python3
"""Tests for await_ci.py -- the master-CI wait a session runs after a merge.

Every rule here is an accept/reject pair. A gate that is only ever observed passing is
indistinguishable from one that cannot go red, and this one decides whether a deploy
proceeds -- so each case that must pass has a sibling that must fail.

Run: uv run pytest scripts/deploy_tools/tests/release/test_await_ci.py
"""

from deploy_tools import await_ci, ci_stall
import pytest
from ci_verdict import CheckRun, CheckSuite


GATE = "prek (lint + validate + tests + secrets)"
REQUIRED = frozenset({GATE})
GREEN = [CheckRun(GATE, "completed", "success")]
RED = [CheckRun(GATE, "completed", "failure")]
RUNNING = [CheckRun(GATE, "in_progress", None)]


class _Clock:
    """A clock that only `sleep` advances, so a wait costs no real time and still ends."""

    now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _wait(sha, fetch, *, budget=900, clock=None, suites=lambda _s: [], **reads):
    """await_ci.wait on `sha`, polling every 20 fake seconds."""
    clock = clock or _Clock()
    return await_ci.wait(
        sha,
        budget,
        20,
        sleep=clock.sleep,
        clock=clock,
        fetch=fetch,
        fetch_suites=suites,
        **reads,
    )


def test_red_sha_is_flagged():
    """land.sh reads exit 1 as a red commit, and 75 as one still worth waiting for."""
    assert _wait("abc", lambda _s: RED) == (1, "abc: CI RED")


def test_unreachable_api_is_pending_not_pass():
    """The gate fails closed or it is not a gate."""

    def boom(_sha):
        raise TimeoutError("api unreachable")

    assert await_ci.verdict_for("abc", boom, REQUIRED) == "pending"


def test_no_verdict_sha_resolves_to_the_tip_when_it_is_an_ancestor():
    resolved = await_ci.resolve_sha(
        "aaa",
        fetch_tip=lambda: "bbb",
        is_ancestor=lambda a, b: (a, b) == ("aaa", "bbb"),
    )
    assert resolved == "bbb"


def test_no_verdict_sha_does_not_resolve_to_an_unrelated_tip():
    """The reject half: an unrelated tip says nothing about this commit.

    Following it would report somebody else's verdict as this PR's.
    """
    resolved = await_ci.resolve_sha(
        "aaa", fetch_tip=lambda: "ccc", is_ancestor=lambda _a, _b: False
    )
    assert resolved == "aaa"


def _suite(status, conclusion, runs):
    return CheckSuite.parse(
        {"status": status, "conclusion": conclusion, "latest_check_runs_count": runs}
    )


def test_a_suite_still_queued_keeps_waiting():
    """A queued suite is a run that may yet register; chasing the tip here would report
    somebody else's result as this commit's."""
    suites = [_suite("queued", None, 0)]
    assert not await_ci._cancelled_before_any_run_registered([], suites, REQUIRED)


def _wait_beside_a_green_tip(monkeypatch, suites):
    """wait() on `old`, which has `suites` and no runs, while the tip after it is green."""
    monkeypatch.setattr(
        await_ci, "resolve_sha", lambda sha: "tip" if sha == "old" else sha
    )
    return _wait(
        "old",
        {"old": [], "tip": GREEN}.__getitem__,
        budget=60,
        suites={"old": suites, "tip": []}.__getitem__,
    )


def test_wait_follows_the_tip_when_the_workflow_was_cancelled_before_registering(
    monkeypatch,
):
    """The merge commit's cancelled CI suite held no runs beside a finished one, so the
    required name never appeared and two waits sat out 2400s."""
    suites = [_suite("completed", "success", 2), _suite("completed", "cancelled", 0)]
    assert _wait_beside_a_green_tip(monkeypatch, suites) == (0, "tip: CI green")


def test_wait_does_not_follow_the_tip_for_a_fresh_sha(monkeypatch):
    """The reject half: no suites at all means the run has not registered, so the wait must
    stay on the SHA it was given and run out its budget."""
    code, msg = _wait_beside_a_green_tip(monkeypatch, [])
    assert code == 75
    assert msg.startswith("old:")


def _actions_suite(status):
    return CheckSuite.parse({"app": {"slug": "github-actions"}, "status": status})


def test_a_sha_with_no_actions_suite_reads_as_a_dropped_push():
    """GitHub delivered no push event, so no app registered anything at all."""
    assert await_ci._push_was_dropped([], [], REQUIRED)
    other_apps = [
        CheckSuite.parse({"app": {"slug": "gitguardian"}, "status": "queued"})
    ]
    assert await_ci._push_was_dropped([], other_apps, REQUIRED)


def test_descendant_verdict_skips_a_pending_commit_for_a_green_one():
    runs_by_sha = {"near": [], "middle": GREEN, "tip": GREEN}
    found = await_ci.descendant_verdict(
        "old",
        fetch=lambda s: runs_by_sha[s],
        descendants=lambda _s: ["near", "middle", "tip"],
    )
    assert found == ("middle", "pass")


def _wait_on_dropped(suites, descendant_runs, late_runs=()):
    """wait() on a SHA with no runs, past the grace, with one descendant `next`.

    The descendant's runs, and `late_runs` for the SHA itself, land one poll after the grace.
    """
    clock = _Clock()

    def fetch(sha):
        if clock.now <= await_ci.DROPPED_PUSH_GRACE_S + 20:
            return []
        return list(late_runs) if sha == "old" else descendant_runs

    return _wait(
        "old",
        fetch,
        budget=await_ci.DROPPED_PUSH_GRACE_S * 2,
        clock=clock,
        suites=lambda _s: suites,
        descendants=lambda _s: ["next"],
    )


def test_wait_takes_a_green_descendant_of_a_dropped_push():
    code, msg = _wait_on_dropped([], GREEN)
    assert code == 0
    assert msg.startswith("next: CI green")


def test_wait_does_not_take_a_descendant_while_an_actions_suite_is_queued():
    """The reject half: a registered CI run is this SHA's own verdict, still on its way."""
    code, msg = _wait_on_dropped([_actions_suite("queued")], GREEN)
    assert code == 75
    assert msg.startswith("old:") and "never ran CI" not in msg


def test_a_late_push_whose_run_registers_after_the_grace_keeps_its_own_verdict():
    """The reject half: a run arriving after the grace is a late push, not a dropped one."""
    code, msg = _wait_on_dropped([], GREEN, late_runs=RUNNING)
    assert code == 75
    assert msg.startswith("old:") and "never ran CI" not in msg


def test_a_run_less_tip_names_ci_then_a_promote_dispatch_with_the_full_sha():
    """`deploy.sh` refuses every k8s tag, and promote.yml refuses an abbreviated `sha`."""
    tip = "a" * 40
    code, msg = _wait(
        "old",
        lambda _s: [],
        budget=await_ci.DROPPED_PUSH_GRACE_S * 2,
        descendants=lambda _s: [tip],
        fetch_tip=lambda: tip,
    )
    assert code == await_ci.CI_UNPROVEN, msg
    assert "gh workflow run ci.yml --ref master" in msg, msg
    assert f"--ref master -f sha={tip}`" in msg, msg
    assert "deploy.sh" not in msg, msg


def test_a_red_descendant_of_a_dropped_push_ends_the_wait_at_once():
    """The red never changes, so the wait names the way out without using its budget."""
    clock = _Clock()
    code, msg = _wait(
        "old",
        lambda sha: RED if sha == "red" else [],
        clock=clock,
        descendants=lambda _s: ["red", "fix"],
        fetch_tip=lambda: "fix",
    )
    assert code == await_ci.CI_UNPROVEN, msg
    assert clock.now == await_ci.DROPPED_PUSH_GRACE_S
    assert "red, the nearest later commit" in msg and "-f sha=fix`" in msg, msg


_DRAFT_RUN = [
    CheckRun(name, "completed", "skipped")
    for name in (
        GATE,
        "prove the pushed tree was tested",
        "pytest (shard ${{ matrix.shard }})",
        "hooks (lint + validate + secrets + docs)",
    )
]


@pytest.mark.parametrize(
    "ready_gate, names_the_draft",
    [
        ([], True),
        # The reject half: the ready run's gate has registered, so its verdict is on its way.
        ([CheckRun(GATE, "queued", None)], False),
        (RUNNING, False),
    ],
)
def test_a_head_whose_only_ci_skipped_as_a_draft_says_so(ready_gate, names_the_draft):
    """`land.sh` waited 1740s on such a head with no line naming why."""
    code, msg = _wait("e9ec9143569607f8", lambda _s: _DRAFT_RUN + ready_gate, budget=0)
    assert code == 75
    assert (ci_stall.DRAFT_SKIPPED in msg) is names_the_draft
