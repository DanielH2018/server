"""`Landing.view` retries a transient `gh` read failure before it refuses the landing.

Four landings were refused from 2026-10-15 to 2026-10-17 on one GraphQL i/o timeout each. A
timeout, a 5xx or a dropped connection is retried, three attempts in all, with a 5s and then a
15s backoff. A 4xx is an answer, so the landing refuses on it at once.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_view_retries.py
"""

import subprocess

import pytest

from deploy_tools.land_lib import merge, policy, stale_base
from deploy_tools.land_lib.outcome import Cause, Outcome
from deploy_tools.land_lib.pr_json import parse_file
from lib import gh_rate_limit
from lib.proc_testing import fake_bin, path_with

# What gh exits with when GitHub's GraphQL endpoint does not answer.
IO_TIMEOUT = subprocess.CalledProcessError(
    1,
    "gh",
    stderr='Post "https://api.github.com/graphql": read tcp 10.0.0.2:51234->'
    "140.82.112.6:443: i/o timeout",
)
# gh's own subprocess timeout in `lib.gh`, which `view` reports as "gh timed out".
SUBPROCESS_TIMEOUT = subprocess.TimeoutExpired("gh", 60)
RESET = subprocess.CalledProcessError(
    1,
    "gh",
    stderr='Post "https://api.github.com/graphql": read tcp 10.0.0.2:51234->'
    "140.82.112.6:443: read: connection reset by peer",
)
SERVER_ERROR = subprocess.CalledProcessError(1, "gh", stderr="HTTP 502: Bad Gateway")
NOT_FOUND = subprocess.CalledProcessError(
    1, "gh", stderr="HTTP 404: Not Found (https://api.github.com/graphql)"
)
ANSWER = {"headRefOid": "a" * 40}


def _reads(ln, outcomes: list) -> list:
    """Point `gh_json` at `outcomes` in order: an exception is raised, anything else returned.

    Returns the list of argv tuples gh was called with, so a test can count the attempts.
    """
    attempts: list = []
    queue = list(outcomes)

    def gh_json(*args, **kwargs):
        attempts.append(args)
        nxt = queue.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    ln.tools.gh_json = gh_json
    return attempts


def _view_or_fail(ln) -> dict:
    """`ln.view`, with a refusal reported as this test's failure rather than as an error."""
    try:
        return dict(ln.view("headRefOid"))
    except Outcome as exc:
        pytest.fail(f"the landing refused on a transient read: {exc.error}")


def _sleeps(calls: list) -> list:
    return [c[1][0] for c in calls if c[0] == "sleep"]


@pytest.mark.parametrize(
    "transient",
    [IO_TIMEOUT, SUBPROCESS_TIMEOUT, RESET],
    ids=["graphql-io-timeout", "gh-subprocess-timeout", "connection-reset"],
)
def test_a_read_that_goes_unanswered_twice_then_answers_continues_the_landing(
    landing, transient
):
    ln, _ = landing()
    attempts = _reads(ln, [transient, transient, ANSWER])
    assert _view_or_fail(ln) == ANSWER
    assert len(attempts) == 3


def test_a_read_that_times_out_three_times_refuses_and_names_the_timeout(landing):
    ln, _ = landing()
    attempts = _reads(ln, [IO_TIMEOUT, IO_TIMEOUT, IO_TIMEOUT])
    with pytest.raises(Outcome) as exc:
        ln.view("headRefOid")
    assert len(attempts) == 3
    assert exc.value.rc == 1
    assert "timeout" in exc.value.error
    # The line says the read failed after its retries, so it does not read as a policy refusal.
    assert "retr" in exc.value.error or "3 attempts" in exc.value.error


def test_a_read_that_hits_a_404_after_a_timeout_refuses_without_a_third_attempt(
    landing,
):
    """A 404 is GitHub answering, so the retry loop stops on it at once.

    A plain 404 on the first read already refuses at once today; the timeout in front is what
    makes this a check on the retry loop rather than on the code that has no loop.
    """
    ln, calls = landing()
    attempts = _reads(ln, [IO_TIMEOUT, NOT_FOUND, ANSWER])
    with pytest.raises(Outcome) as exc:
        ln.view("headRefOid")
    assert len(attempts) == 2
    assert exc.value.rc == 1 and "HTTP 404" in exc.value.error
    assert _sleeps(calls) == [5]


@pytest.mark.parametrize(
    ("answers", "cause"),
    [([RESET] * 3, Cause.READ_FAILED), ([NOT_FOUND], None)],
    ids=["three-resets", "a-404"],
)
def test_only_a_read_github_never_answered_ends_read_failed(landing, answers, cause):
    ln, _ = landing()
    _reads(ln, answers)
    with pytest.raises(Outcome) as exc:
        ln.view("headRefOid")
    assert (exc.value.verdict, exc.value.cause) == ("refused", cause)


def test_a_read_that_fails_after_the_landings_own_merge_carries_no_cause(landing):
    ln, _ = landing()
    ln.direct_merge_subject = "Land it"
    assert merge._merge_directly(ln, "a" * 40, []) == ""
    _reads(ln, [RESET] * 3)
    with pytest.raises(Outcome) as exc:
        ln.view("state,mergeable,headRefOid")
    assert exc.value.cause is None, "refused with next=rerun reads as nothing merged"


def test_a_5xx_is_retried_like_a_timeout(landing):
    ln, _ = landing()
    attempts = _reads(ln, [SERVER_ERROR, SERVER_ERROR, ANSWER])
    assert _view_or_fail(ln) == ANSWER
    assert len(attempts) == 3


def test_the_retries_back_off_5s_then_15s(landing):
    ln, calls = landing()
    _reads(ln, [IO_TIMEOUT, IO_TIMEOUT, ANSWER])
    # Whether the read ends in an answer is the first test's claim; this one reads the waits.
    try:
        ln.view("headRefOid")
    except Outcome:
        pass
    assert _sleeps(calls) == [5, 15]


# The other read-only gh calls a landing can refuse on, each with an answer it accepts.
_FILES = [[{"status": "modified", "filename": "docs/a.md"}]]
_OTHER_READS = {
    "policy-file-list": (_FILES, lambda ln: policy._list(ln, "files", parse_file)),
    "stale-base-file-list": (_FILES, stale_base._pr_paths),
    "compare": (["docs/a.md"], lambda ln: stale_base.master_paths_since(ln, "a" * 40)),
    "repo-visibility": (
        {"visibility": "public"},
        lambda ln: merge._refuse_private_repo(ln),
    ),
}


@pytest.mark.parametrize("answer,read", _OTHER_READS.values(), ids=_OTHER_READS)
def test_the_other_read_only_gh_calls_retry_a_timeout_too(landing, answer, read):
    ln, calls = landing()
    attempts = _reads(ln, [IO_TIMEOUT, SERVER_ERROR, answer])
    try:
        read(ln)
    except Outcome as exc:
        pytest.fail(f"the landing refused on a transient read: {exc.error}")
    assert len(attempts) == 3
    assert _sleeps(calls) == [5, 15]


@pytest.mark.parametrize(
    "read", [r for _, r in _OTHER_READS.values()], ids=_OTHER_READS
)
def test_the_other_read_only_gh_calls_end_read_failed_too(landing, read):
    ln, _ = landing()
    _reads(ln, [IO_TIMEOUT] * 3)
    with pytest.raises(Outcome) as exc:
        read(ln)
    assert (exc.value.verdict, exc.value.cause) == ("refused", Cause.READ_FAILED)


RATE_LIMITED = subprocess.CalledProcessError(
    1, "gh", stderr="gh: You have exceeded a secondary rate limit. (HTTP 403)"
)


def test_a_rate_limited_read_waits_and_continues(landing):
    """The 2026-11-11 refusal: a rate-limit 403 waits instead of refusing the landing."""
    ln, calls = landing()
    attempts = _reads(ln, [RATE_LIMITED, ANSWER])
    assert _view_or_fail(ln) == ANSWER
    assert len(attempts) == 2
    assert _sleeps(calls) == [gh_rate_limit.SECONDARY_WAIT_S]


def test_a_read_still_rate_limited_after_its_waits_refuses(landing):
    ln, calls = landing()
    _reads(ln, [RATE_LIMITED] * (gh_rate_limit.WAITS + 1))
    with pytest.raises(Outcome) as exc:
        ln.view("headRefOid")
    assert "rate limit" in exc.value.error
    assert exc.value.cause == Cause.READ_FAILED
    assert _sleeps(calls) == [gh_rate_limit.SECONDARY_WAIT_S] * gh_rate_limit.WAITS


GRAPHQL_RATE_LIMITED = subprocess.CalledProcessError(
    1, "gh", stderr="GraphQL: API rate limit already exceeded for user ID 41801780."
)


def test_a_read_refused_by_the_spent_graphql_quota_waits_and_continues(
    landing, monkeypatch, tmp_path, capsys
):
    """GraphQL's message says "already exceeded"."""
    # A `gh` that reports no reset, so the wait is the fixed fallback rather than the clock's.
    monkeypatch.setenv("PATH", path_with(fake_bin(tmp_path, gh="exit 0\n")))
    ln, calls = landing()
    _reads(ln, [GRAPHQL_RATE_LIMITED, ANSWER])
    assert _view_or_fail(ln) == ANSWER
    pause = gh_rate_limit.UNKNOWN_RESET_WAIT_S
    assert sum(_sleeps(calls)) == pause
    assert f"hit the GitHub rate limit; waiting {pause}s" in capsys.readouterr().out
