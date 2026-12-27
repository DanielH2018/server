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

from deploy_tools.land_lib import options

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


def test_empty_required_set_refuses_rather_than_disarming(capsys):
    """An operator empties CI_CONTEXTS to disarm the gate, and await_ci names that
    as a disarmed gate before it reads GitHub, rather than reporting a verdict."""

    def wait(sha, *_args, **_kwargs):
        return 0, await_ci.verdict_for(sha, lambda _s: [], frozenset())

    assert await_ci.main(["abc"], wait=wait, token=lambda: "t") == 2
    assert capsys.readouterr().out == ""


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


@pytest.mark.parametrize("suites", [(), (_actions_suite("queued"),)])
def test_an_anonymous_wait_stays_well_under_the_hourly_quota(suites):
    """An anonymous host shares 60 requests an hour across its anonymous readers.

    With no `suites` GitHub never ran CI for the SHA, and ten descendants stay pending. A
    queued Actions suite is instead a run that never registers.
    """
    budget = options.Options.ci_timeout
    clock = _Clock()
    requests = []

    code, _msg = await_ci.wait(
        "old",
        budget,
        await_ci.poll_interval(20, False, budget),
        sleep=clock.sleep,
        clock=clock,
        fetch=lambda sha: requests.append(sha) or [],
        fetch_suites=lambda sha: requests.append(sha) or list(suites),
        descendants=lambda _s: [f"d{i}" for i in range(await_ci.DESCENDANT_LIMIT)],
        fetch_tip=lambda: "d9",
        walk_descendants=False,
    )
    assert code == 75
    assert len(requests) <= 30


def test_wait_takes_a_green_descendant_of_a_dropped_push():
    code, msg = _wait_on_dropped([], GREEN)
    assert code == 0
    assert msg.startswith("next: CI green")


def test_wait_does_not_take_a_descendant_while_an_actions_suite_is_queued():
    """The reject half: a registered CI run is this SHA's own verdict, still on its way."""
    code, msg = _wait_on_dropped([_actions_suite("queued")], GREEN)
    assert code == 75
    assert msg.startswith("old:") and "never ran CI" not in msg


def test_a_dropped_push_whose_descendant_ci_is_in_flight_times_out_saying_why():
    """The reject half of CI_UNPROVEN: a run on its way makes a re-run converge."""
    code, msg = _wait_on_dropped([], RUNNING)
    assert code == 75
    assert "GitHub never ran CI" in msg and "re-run converges" in msg


def test_a_late_push_whose_run_registers_after_the_grace_keeps_its_own_verdict():
    """The reject half: a run arriving after the grace is a late push, not a dropped one."""
    code, msg = _wait_on_dropped([], GREEN, late_runs=RUNNING)
    assert code == 75
    assert msg.startswith("old:") and "never ran CI" not in msg


def _run_less_tip(chain, tip="tip"):
    return await_ci.run_less_tip(
        "old",
        fetch=lambda _s: [],
        fetch_suites=lambda _s: [],
        descendants=lambda _s: chain,
        fetch_tip=lambda: tip,
    )


def test_run_less_tip_names_the_tip_when_no_commit_from_the_sha_has_ci():
    assert _run_less_tip(["next", "tip"]) == "tip"
    assert _run_less_tip([], tip="old") == "old"
    # No descendants because `old` is off master, not because it is the tip.
    assert _run_less_tip([], tip="other") == ""


def test_wait_keeps_polling_past_a_red_descendant_while_a_later_one_is_in_flight():
    """At merge time: the fix's CI is still running when the red one is found."""
    clock = _Clock()

    def fetch(sha):
        if sha == "fix":
            return GREEN if clock.now >= 600 else RUNNING
        return RED if sha == "red" else []

    code, msg = _wait(
        "old",
        fetch,
        clock=clock,
        descendants=lambda _s: ["red", "fix"],
        fetch_tip=lambda: "fix",
    )
    assert code == await_ci.CI_UNPROVEN, msg
    assert "fix" in msg and "gh workflow run promote.yml" in msg
    assert "deploy.sh" not in msg, msg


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


def _wait_past_reds(runs_by_sha, chain, queued=()):
    """wait() on dropped `m` over a fixed descendant `chain`; returns (code, msg, elapsed).

    A commit with runs has a completed Actions suite, one in `queued` a queued one, and any
    other none.
    """
    clock = _Clock()
    suites = {sha: [_actions_suite("completed")] for sha in runs_by_sha}
    suites |= {sha: [_actions_suite("queued")] for sha in queued}
    code, msg = _wait(
        "m",
        lambda s: runs_by_sha.get(s, []),
        clock=clock,
        suites=lambda s: suites.get(s, []),
        descendants=lambda _s: chain,
        fetch_tip=lambda: chain[-1],
    )
    return code, msg, clock.now


@pytest.mark.parametrize(
    "between",
    [{"d2": [CheckRun(GATE, "completed", "cancelled")]}, {}],
    ids=["cancelled-by-the-next-push", "push-dropped-too"],
)
def test_a_descendant_with_no_verdict_between_reds_does_not_hold_the_wait_to_its_deadline(
    between,
):
    code, msg, elapsed = _wait_past_reds(
        {"d1": RED, "d3": RED, **between}, ["d1", "d2", "d3"]
    )
    assert code == await_ci.CI_RED, msg
    assert elapsed < await_ci.DROPPED_PUSH_GRACE_S + 20, (elapsed, msg)


def test_a_run_less_tip_after_a_red_descendant_ends_ci_unproven():
    """D2 is the master tip and has no CI run, so only dispatching CI converges."""
    code, msg, _elapsed = _wait_past_reds({"d1": RED}, ["d1", "d2"])
    assert code == await_ci.CI_UNPROVEN, msg
    assert "gh workflow run ci.yml --ref master" in msg, msg


def test_a_tip_with_an_actions_suite_after_a_red_descendant_ends_red_at_the_deadline():
    """The reject half: a tip whose CI is queued may still settle, so it is no dispatch case."""
    code, msg, _elapsed = _wait_past_reds({"d1": RED}, ["d1", "d2"], queued=["d2"])
    assert code == await_ci.CI_RED, msg
    assert "gh workflow run" not in msg, msg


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
