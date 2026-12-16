"""publish_pr.py `unlanded`: the guard the three crons run before they commit, and the
backstop merge of a green PR whose landing died.
"""

import subprocess

import pytest

from deploy_tools import publish_pr
from ci_verdict import CI_GATE_NAME, CI_GATE_NEEDS_JOBS
from _publish_pr_fakes import TIMEOUT, Recorder, cp


# --- unlanded: is a previous run's branch still on origin --------------------------------------

_HEAD = "9f8e7d6\trefs/heads/docs-refresh/2026-09-03-0600"


def _unlanded(rec: Recorder) -> publish_pr.PublishOutcome:
    return publish_pr.unlanded("docs-refresh/", rec.tools())


def test_no_remote_head_means_nothing_is_unlanded():
    out = _unlanded(Recorder({"git ls-remote": cp(0, out="")}))
    assert out.rc == publish_pr.UNLANDED_NOTHING
    assert out.message == ""


def test_an_unreachable_origin_fails_closed():
    """`|| true` here would read an unreachable origin as "no stale branch" and publish."""
    rec = Recorder({"git ls-remote": cp(128, err="Could not resolve host: github.com")})
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_ORIGIN_UNREADABLE
    assert "Could not resolve host" in out.message
    assert not any(c[0] == "gh" for c in rec.calls), (
        "the PR lookup must not run when origin could not be read"
    )


def test_a_remote_head_with_an_open_pr_is_the_benign_code():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(
                0, out='[{"number": 41, "headRefName": "docs-refresh/2026-09-03-0600"}]'
            ),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert "PR #41" in out.message
    assert out.branch == "docs-refresh/2026-09-03-0600"


_OPEN_PR = '[{"number": 41, "headRefName": "docs-refresh/2026-09-03-0600"}]'


def _view(
    review: str, *conclusions: str, mergeable: str = "MERGEABLE"
) -> subprocess.CompletedProcess[str]:
    """A PR view whose first check is the CI gate, then one unnamed-job check per conclusion."""
    rollup = ",".join(
        f'{{"name": "{CI_GATE_NAME if i == 0 else f"job{i}"}", "conclusion": "{c}"}}'
        for i, c in enumerate(conclusions)
    )
    return cp(
        0,
        out=f'{{"headRefOid": "abc1234def", "mergeable": "{mergeable}", '
        f'"reviewDecision": "{review}", "statusCheckRollup": [{rollup}]}}',
    )


def test_a_green_pr_with_no_landing_is_merged_at_its_head():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _view("", "SUCCESS", "SKIPPED"),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN, "this run still skips on it"
    assert "merged at abc1234d" in out.message
    merge = [c for c in rec.calls if c[:2] == ("gh", "api")]
    assert merge == [
        (
            "gh",
            "api",
            "-X",
            "PUT",
            "repos/{owner}/{repo}/pulls/41/merge",
            "-f",
            "merge_method=squash",
            "-f",
            "sha=abc1234def",
        )
    ]


@pytest.mark.parametrize(
    "view",
    [
        _view("", "SUCCESS", ""),
        _view("", "SUCCESS", "CANCELLED"),
        _view(""),
        _view("CHANGES_REQUESTED", "SUCCESS"),
        cp(1, err="HTTP 502"),
    ],
    ids=[
        "check-pending",
        "cancelled-stays-out-of-failing",
        "no-checks-yet",
        "changes-requested",
        "view-failed",
    ],
)
def test_a_pr_that_is_not_stalled_is_left_to_its_landing(view):
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": view,
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert out.message.startswith(
        "PR #41 from a previous run is still open (docs-refresh/2026-09-03-0600, mergeable="
    )
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


@pytest.mark.parametrize(
    "red",
    [
        '{"name": "pytest", "conclusion": "FAILURE"}',
        '{"name": "pytest", "conclusion": "TIMED_OUT"}',
        '{"context": "pytest", "state": "ERROR"}',
    ],
    ids=["check-run-failed", "check-run-timed-out", "status-context-error"],
)
def test_an_open_pr_with_a_failed_check_is_the_red_code(red):
    """A red PR read as 2, which the crons report up, while it blocked every run.

    Another check still running does not soften it: one failure already stops the landing.
    """
    rollup = f'[{{"name": "lint", "conclusion": "SUCCESS"}}, {{"name": "gate", "conclusion": ""}}, {red}]'
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": cp(
                0,
                out=f'{{"headRefOid": "abc1234def", "reviewDecision": "", "statusCheckRollup": {rollup}}}',
            ),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_RED
    assert out.message == (
        "PR #41 from a previous run is open with failed checks (pytest) on "
        "docs-refresh/2026-09-03-0600; its landing has stopped and every later run skips "
        "until it is fixed or closed"
    )
    assert out.branch == "docs-refresh/2026-09-03-0600"
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


def _rollup_view(*checks: tuple[str, str]) -> subprocess.CompletedProcess[str]:
    rollup = ",".join(f'{{"name": "{n}", "conclusion": "{c}"}}' for n, c in checks)
    return cp(
        0,
        out=f'{{"headRefOid": "abc1234def", "reviewDecision": "", '
        f'"statusCheckRollup": [{rollup}]}}',
    )


_SHARD = sorted(CI_GATE_NEEDS_JOBS)[0]


@pytest.mark.parametrize(
    ("need", "rc"),
    [
        ("CANCELLED", publish_pr.UNLANDED_PR_OPEN),
        ("FAILURE", publish_pr.UNLANDED_PR_RED),
    ],
    ids=["cancelled-run-excuses-the-gate", "failed-need-keeps-the-gate-red"],
)
def test_a_failed_gate_is_red_only_when_no_cancellation_explains_it(need, rc):
    """The gate is `if: always()`, so a cancelled run fails it on a head no job failed."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _rollup_view((_SHARD, need), (CI_GATE_NAME, "FAILURE")),
        }
    )
    out = _unlanded(rec)
    assert out.rc == rc, out.message
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


def test_a_cancelled_run_does_not_excuse_a_red_check_outside_the_gate():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _rollup_view(
                (_SHARD, "CANCELLED"),
                (CI_GATE_NAME, "FAILURE"),
                ("image-smoke", "FAILURE"),
            ),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_RED
    assert "failed checks (image-smoke)" in out.message


_APP_ONLY_ROLLUP = '[{"name": "GitGuardian Security Checks", "conclusion": "SUCCESS"}]'


def _app_only_view(mergeable: str) -> subprocess.CompletedProcess[str]:
    return cp(
        0,
        out=f'{{"headRefOid": "abc1234def", "mergeable": "{mergeable}", '
        f'"reviewDecision": "", "statusCheckRollup": {_APP_ONLY_ROLLUP}}}',
    )


def test_a_conflicting_pr_is_the_red_code():
    """GitHub runs no CI on a conflicting PR, so it read as 2 while blocking every run."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _app_only_view("CONFLICTING"),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_RED
    assert out.message.startswith(
        "PR #41 from a previous run conflicts with its base on "
        "docs-refresh/2026-09-03-0600; GitHub runs no CI on a conflicting PR"
    )
    assert out.branch == "docs-refresh/2026-09-03-0600"
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


@pytest.mark.parametrize("mergeable", ["MERGEABLE", "UNKNOWN"])
def test_a_pr_github_has_not_marked_conflicting_stays_the_benign_code(mergeable):
    """An UNKNOWN that outlasts the re-reads is left to the next run, not read as a conflict."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _view("", "SUCCESS", "", mergeable=mergeable),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert f"mergeable={mergeable})" in out.message


def _pr_views(rec: Recorder) -> int:
    return sum(c[:3] == ("gh", "pr", "view") for c in rec.calls)


@pytest.mark.parametrize(
    "first",
    [_app_only_view("UNKNOWN"), cp(1, err="HTTP 502")],
    ids=["unknown", "view-failed"],
)
def test_an_undecided_first_read_is_read_again_and_a_conflict_closes_the_pr(first):
    """GitHub answers UNKNOWN on the first read after the base moves; one cycle was lost to it."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": [first, _app_only_view("CONFLICTING")],
        }
    )
    out = publish_pr.unlanded("docs-refresh/", rec.tools(), regenerable=True)
    assert out.rc == publish_pr.UNLANDED_NOTHING
    assert "closed PR #41" in out.message
    assert _pr_views(rec) == 2
    assert rec.sleeps == [publish_pr.MERGEABLE_REREAD_S]


def test_a_failed_first_read_does_not_hide_a_red_check_on_the_re_read():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": [cp(1, err="HTTP 502"), _view("", "FAILURE")],
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_RED
    assert f"failed checks ({CI_GATE_NAME})" in out.message


def test_a_pr_that_stays_undecided_is_read_a_bounded_number_of_times():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": cp(1, err="HTTP 502"),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert "mergeable=unread)" in out.message
    assert _pr_views(rec) == 1 + publish_pr.MERGEABLE_REREADS


def test_a_view_whose_rollup_does_not_parse_reads_as_unread():
    malformed = cp(
        0,
        out='{"headRefOid": "abc1234def", "mergeable": "MERGEABLE", '
        '"reviewDecision": "", "statusCheckRollup": {"nodes": []}}',
    )
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": malformed,
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert "mergeable=unread)" in out.message
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


def test_a_decided_first_read_spends_no_second_view():
    """Every re-read spends from the shared 60/hour quota, so a decided answer is final."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _view("", "SUCCESS", "", mergeable="MERGEABLE"),
        }
    )
    _unlanded(rec)
    assert _pr_views(rec) == 1
    assert rec.sleeps == []


def test_a_rollup_without_the_ci_gate_is_not_merged():
    """An app's lone passing check is a PR whose CI never ran, not a green one."""
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _app_only_view("MERGEABLE"),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert not any(c[:2] == ("gh", "api") for c in rec.calls)


def test_a_refused_backstop_merge_is_reported():
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _view("", "SUCCESS"),
            "gh api -X": cp(1, err="Head branch was modified"),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_PR_OPEN
    assert "the merge was refused" in out.message
    assert "Head branch was modified" in out.message


def test_a_remote_head_with_no_open_pr_is_the_stuck_code():
    """The state a failed `gh pr create` leaves: a branch on origin, no PR, no local trace."""
    rec = Recorder({"git ls-remote": cp(0, out=_HEAD), "gh pr list": cp(0, out="[]")})
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_NO_PR
    assert "NO open PR" in out.message


def test_an_open_pr_on_a_sibling_branch_does_not_clear_an_orphan():
    """Two heads under one prefix is the state orphans accumulate into.

    Matching the PR by prefix would return the sibling's number, downgrade the stuck state to
    the benign one, and name the wrong branch while doing it.
    """
    rec = Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(
                0, out='[{"number": 41, "headRefName": "docs-refresh/2026-09-04-1800"}]'
            ),
        }
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_NO_PR
    assert out.branch == "docs-refresh/2026-09-03-0600"
    assert "NO open PR" in out.message


def test_an_origin_that_never_answers_is_bounded_and_fails_closed():
    """`lib.git.git` has no default timeout and this runs under the git-tree lock.

    An unbounded ls-remote against a blackholed origin holds the git-tree lock against `homelab-checkout-sync`, which skips
    a run while it waits. A raise here would also reach the calling cron as a flattened Python traceback.
    """
    rec = Recorder(
        {"git ls-remote": subprocess.TimeoutExpired(cmd=["git"], timeout=30.0)}
    )
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_ORIGIN_UNREADABLE
    assert "did not answer within 30s" in out.message
    assert not any(c[0] == "gh" for c in rec.calls)


def test_the_pre_flight_bounds_its_own_ls_remote():
    """The bound must reach the transport, not just exist as a constant."""
    seen: dict[str, object] = {}

    def git(*args: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen[args[0]] = kwargs.get("timeout")
        return cp()

    publish_pr.unlanded(
        "t/",
        publish_pr.PublishTools(
            git=git, gh=lambda *a, **kw: cp(), land=lambda *a, **kw: cp()
        ),
    )
    assert seen["ls-remote"] == publish_pr.LS_REMOTE_TIMEOUT_S


def test_a_pr_lookup_that_times_out_cannot_clear_the_branch():
    """ls-remote decides; the PR number only labels. A `gh` failure must not read as clean."""
    rec = Recorder({"git ls-remote": cp(0, out=_HEAD), "gh pr list": TIMEOUT})
    out = _unlanded(rec)
    assert out.rc == publish_pr.UNLANDED_NO_PR
    assert "did not answer" in out.message


def test_the_clean_path_spends_no_gh_call():
    """The quota that makes `gh` time out is 60/hour and shared per host.

    ls-remote goes over git's own credential path, so the common case costs nothing from it.
    """
    rec = Recorder({"git ls-remote": cp(0, out="")})
    _unlanded(rec)
    assert not any(c[0] == "gh" for c in rec.calls)


def _conflicting(close: subprocess.CompletedProcess[str]) -> Recorder:
    return Recorder(
        {
            "git ls-remote": cp(0, out=_HEAD),
            "gh pr list": cp(0, out=_OPEN_PR),
            "gh pr view": _app_only_view("CONFLICTING"),
            "gh pr close": close,
        }
    )


def test_a_regenerable_conflicting_pr_is_closed_with_its_branch_and_clears_the_gate():
    rec = _conflicting(cp(0))
    out = publish_pr.unlanded("docs-refresh/", rec.tools(), regenerable=True)
    assert out.rc == publish_pr.UNLANDED_NOTHING
    assert "closed PR #41 and deleted docs-refresh/2026-09-03-0600" in out.message
    close = [c for c in rec.calls if c[:3] == ("gh", "pr", "close")]
    assert len(close) == 1 and close[0][3] == "41" and "--delete-branch" in close[0]


def test_a_regenerable_conflicting_pr_whose_close_fails_stays_the_red_code():
    rec = _conflicting(cp(1, err="HTTP 403: Resource not accessible"))
    out = publish_pr.unlanded("docs-refresh/", rec.tools(), regenerable=True)
    assert out.rc == publish_pr.UNLANDED_PR_RED
    assert "closing it failed: HTTP 403" in out.message
