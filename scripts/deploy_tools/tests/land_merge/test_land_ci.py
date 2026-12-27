"""The master CI wait.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_ci.py
"""

import pytest
from ci_verdict import CheckRun

from _land_fakes import FIRST_PARENT, MERGE_SHA, Fakes
from deploy_tools.land_lib import ci
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.tools import CiVerdict
from lib.exit_codes import CI_DISARMED, CI_PENDING, CI_RED, CI_UNPROVEN


@pytest.mark.parametrize(
    "rc, verdict, code",
    [
        pytest.param(CI_RED, "ci-red", 1, id="red"),
        pytest.param(CI_PENDING, "ci-timeout", 75, id="no-verdict-yet"),
        pytest.param(CI_UNPROVEN, "ci-unproven", 1, id="no-verdict-can-arrive"),
        pytest.param(CI_DISARMED, "refused", 1, id="disarmed-gate"),
        pytest.param(3, "refused", 1, id="undocumented-code"),
    ],
)
def test_red_and_no_verdict_each_end_the_landing_with_a_name(
    landing, rc, verdict, code
):
    ln, _ = landing(Fakes(await_ci=[(rc, "x")]))
    with pytest.raises(Outcome) as exc:
        ci.wait_master_ci(ln, "abc")
    assert (exc.value.rc, exc.value.verdict) == (code, verdict)


def _step_3_over_master(
    landing, tmp_path, monkeypatch, green: list[bool]
) -> tuple[list[str], Outcome | None]:
    """Run step 3's wait on the first of a scratch master's commits; None when it returned.

    `green[i]` says whether commit i went green. A commit that did not has no check run and
    no check suite at all, which is what GitHub left for a dropped push event. The
    REAL await_ci.wait runs over a fake clock and a fake GitHub, and the origin is a real
    repository, so the wait reaches a descendant through whichever git query a fix chooses.
    """
    from deploy_tools import await_ci
    from lib.git_testing import commit, git, init_repo, scrub_process_git_env

    scrub_process_git_env(monkeypatch)
    origin = init_repo(tmp_path / "origin.git", bare=True)
    clone = init_repo(tmp_path / "clone", initial_commit="base")
    git(clone, "remote", "add", "origin", str(origin))
    shas = [commit(clone, f"merge {i}", **{f"f{i}": "1"}) for i in range(len(green))]
    git(clone, "push", "-q", "origin", "master")
    # _fetch_tip and _is_ancestor run git with no cwd, as from land.sh's primary checkout.
    monkeypatch.chdir(clone)

    passed = [
        CheckRun(name, "completed", "success") for name in await_ci.REQUIRED_CONTEXTS
    ]
    runs = {sha: passed if ok else [] for sha, ok in zip(shas, green, strict=True)}
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    def real_wait(sha, timeout_s, on_checks):
        return CiVerdict(
            *await_ci.wait(
                sha,
                timeout_s,
                20,
                sleep=sleep,
                clock=lambda: now[0],
                fetch=lambda s: runs.get(s, []),
                fetch_suites=lambda s: [],
            )
        )

    ln, _ = landing(ci_timeout=900)
    ln.merge_sha = shas[0]
    ln.tools.await_ci = real_wait
    try:
        ci.wait_master_ci(ln, ln.merge_sha)
    except Outcome as exc:
        return shas, exc
    return shas, None


def test_step_3_accepts_the_green_middle_commit_when_the_tip_has_no_run_either(
    landing, tmp_path, monkeypatch, capsys
):
    """Through the accept path, the verdict is the middle commit's.

    The run-less tip stays unaccepted, and the step-3 line names the commit it trusted.
    """
    (_, middle, tip), ended = _step_3_over_master(
        landing, tmp_path, monkeypatch, [False, True, False]
    )
    assert ended is None
    out = capsys.readouterr().out
    assert f"{middle[:8]}: CI green" in out, out
    assert f"{tip[:8]}: CI green" not in out, out


@pytest.mark.parametrize(
    "green", [[False], [False, False]], ids=["merge-is-tip", "all-run-less"]
)
def test_step_3_names_the_tip_when_no_commit_from_the_merge_on_has_a_run(
    landing, tmp_path, monkeypatch, green
):
    """The run-less merge commit is the tip, or every commit after it is run-less too.

    No re-run converges until somebody merges something, so step 3 must not end
    `ci-timeout` (whose resume is a re-run). Its own verdict names the tip, whichever route
    out it then offers.
    """
    shas, ended = _step_3_over_master(landing, tmp_path, monkeypatch, green)
    tip = shas[-1]
    assert ended is not None, "no commit is green, so step 3 cannot accept a verdict"
    detail = ended.error or ""
    assert ended.verdict != "ci-timeout", detail
    assert ended.rc != 75, detail
    assert tip[:8] in detail, detail


def _result(out: str) -> str:
    return next(line for line in out.splitlines() if line.startswith("LAND-RESULT:"))


def test_a_red_master_this_pr_turned_red_needs_a_fix(land_run):
    fakes = Fakes(
        await_ci=[(1, "01234567: CI RED")],
        ci_passed={MERGE_SHA: False, FIRST_PARENT: True},
    )
    rc, out, _, _, _ = land_run([], fakes)
    assert rc == 1
    assert "verdict=ci-red cause=own-red " in _result(out)
    assert " next=fix-and-rerun " in _result(out)
    assert "this PR's change turned it red" in out


def test_a_red_master_this_pr_inherited_waits_for_it_to_clear(land_run):
    for passed in (
        {MERGE_SHA: False, FIRST_PARENT: False},
        {FIRST_PARENT: True},
    ):
        fakes = Fakes(await_ci=[(1, "fedcba98: CI RED")], ci_passed=passed)
        _, out, _, _, _ = land_run([], fakes)
        assert "verdict=ci-red cause=- " in _result(out)
        assert " next=wait:landing-clear " in _result(out)


def test_an_unproven_merge_commit_s_next_action_is_a_dispatch(land_run):
    _, out, _, _, _ = land_run([], Fakes(await_ci=[(CI_UNPROVEN, "no run")]))
    assert "verdict=ci-unproven " in _result(out)
    assert " next=dispatch-and-rerun " in _result(out)
