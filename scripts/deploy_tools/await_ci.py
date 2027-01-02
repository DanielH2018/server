"""The wait for master CI's verdict on one SHA.

PR CI is scoped to changed files, so a whole-tree failure can appear only after the merge.
`hosts/lib/ci_verdict.py:ci_verdict` decides a verdict here as it does for `checkout-sync` and
the builder, so a landing and a host agree. `wait` polls until there is one and returns a
`CI_*` code of `lib/exit_codes.py`.

A SHA GitHub never ran CI for reads green through its nearest green descendant on master.
`descendant_verdict` has the rule and why it is safe.
"""

import os
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from functools import cache, partial

from lib import gh_rate_limit
from lib.exit_codes import CI_GREEN, CI_PENDING, CI_RED, CI_UNPROVEN
from lib.git import git, git_stdout, past_a_fetch_race
from lib.repo_paths import REPO
from deploy_tools import ci_stall
from deploy_tools.promote_lib.ci_contexts import CI_CONTEXTS_SOURCE, read_ci_contexts

# The host-side verdict logic and GitHub request, which checkout-sync and the builder ship.
from lib import host_modules
from lib.json_types import JsonValue, as_object

from builder_ci_grade import read_check_pages
from ci_verdict import (
    CheckRun,
    CheckSuite,
    CIVerdict,
    ci_verdict,
    parse_check_runs,
    parse_check_suites,
)
from github_rest import github_get, github_token

CI_REPO = "DanielH2018/server"

# A freshly pushed SHA has no check suite for its first seconds; read the absence as a dropped push
# only after this long.
DROPPED_PUSH_GRACE_S = 180

DESCENDANT_LIMIT = 10


class RateLimitedError(Exception):
    """GitHub refused a read for the caller's request rate, which says nothing about the SHA.

    It is not a `URLError`, so it passes every catch that reads an unreachable API as pending,
    and `wait` sleeps up to `wait_s` before the next poll.

    Attributes:
        wait_s: the seconds until the quota frees, as the refusal reported them.
        quota: the spent quota's name for `gh_rate_limit.sleep_until_reset`, which ends the
            sleep at its reset; "" for a secondary limit.
    """

    def __init__(self, wait_s: int, quota: str = "") -> None:
        self.wait_s, self.quota = wait_s, quota
        super().__init__(f"GitHub rate limit; the quota frees in {wait_s}s")


def _unless_rate_limited[T](
    read: Callable[[str], list[T]],
) -> Callable[[str], list[T]]:
    """`read`, raising `RateLimitedError` in place of a rate-limit `HTTPError`."""

    def checked(sha: str) -> list[T]:
        try:
            return read(sha)
        except urllib.error.HTTPError as exc:
            pause = gh_rate_limit.http_wait(exc)
            if pause is None:
                raise
            raise RateLimitedError(*pause) from exc

    return checked


@cache
def required_contexts() -> frozenset[str]:
    """The check-run names that must be green, the list every deploy path grades by."""
    return frozenset(read_ci_contexts(REPO / CI_CONTEXTS_SOURCE))


def fetch_check_runs(sha: str) -> list[CheckRun]:
    """Every check-run of one SHA."""
    return parse_check_runs(_github_pages(f"commits/{sha}/check-runs", "check_runs"))


def fetch_check_suites(sha: str) -> list[CheckSuite]:
    """Check-suites for one SHA.

    One per workflow run, present even when the run was cancelled before any job
    registered a check-run. Fetched only when no required run exists, so it costs
    nothing on the ordinary path.
    """
    return parse_check_suites(
        _github_pages(f"commits/{sha}/check-suites", "check_suites")
    )


def _read_quota(name: str) -> JsonValue:
    """One quota's `.resources.<name>` object from GitHub, read as `fetch_check_runs` reads.

    GitHub counts no `rate_limit` read against a quota.
    """
    return quota_of(
        github_get(
            "rate_limit",
            github_token(os.environ, subprocess.run),
            user_agent="await-ci",
        ),
        name,
    )


def quota_of(body: JsonValue, name: str) -> JsonValue:
    """`.resources.<name>` of a `rate_limit` body, or None when it lacks that quota.

    Raises:
        ValueError: the body, or its `resources`, is not a JSON object.
    """
    resources = as_object(
        as_object(body, "rate_limit").get("resources"), "rate_limit.resources"
    )
    return resources.get(name)


def _github_pages(path: str, key: str) -> list[dict]:
    """Every page of a listing, as checkout-sync reads it; short reads raise."""
    token = github_token(os.environ, subprocess.run)
    url = f"repos/{CI_REPO}/{path}"
    return read_check_pages(
        lambda query: github_get(url + query, token, user_agent="await-ci"), key
    )


def verdict_for(
    sha: str,
    fetch: Callable[[str], list[CheckRun]] = fetch_check_runs,
    required: frozenset[str] | set[str] | None = None,
    suites: Callable[[str], list[CheckSuite]] | None = None,
) -> CIVerdict:
    """One SHA's verdict. An unreachable API reads as PENDING.

    Raises:
        RateLimitedError: GitHub refused the read for its rate.
    """
    required = required_contexts() if required is None else required
    try:
        runs = _unless_rate_limited(fetch)(sha)
    except urllib.error.URLError, TimeoutError, ValueError, OSError:
        return CIVerdict.PENDING
    return ci_verdict(runs, required, lambda: (suites or fetch_check_suites)(sha))


def _fetch_tip() -> str:
    # Runs from the primary checkout without the git-tree lock: a fetch touches neither HEAD nor the
    # working tree.
    past_a_fetch_race(
        lambda: git("fetch", "-q", "origin", "master", check=False)
    ).check_returncode()
    return git_stdout("rev-parse", "origin/master")


def _is_ancestor(a: str, b: str) -> bool:
    """Whether `a` is an ancestor of `b`, through the same wrapper `_fetch_tip` uses.

    `lib.git.git` strips every `GIT_*` variable, so an inherited `GIT_DIR` cannot redirect
    this at another repository -- the hazard `lib/git.py`'s docstring records. A raw
    `subprocess.run(["git", ...])` here read the environment's repo while `_fetch_tip` two
    functions above read `cwd`'s.
    """
    return git("merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def resolve_sha(
    sha: str,
    fetch_tip: Callable[[], str] = _fetch_tip,
    is_ancestor: Callable[[str, str], bool] = _is_ancestor,
) -> str:
    """The SHA whose check-runs actually carry a verdict for `sha`.

    Two merges in quick succession cancel the first run, so a commit whose merge was
    immediately followed by another reads `completed cancelled` permanently and polling it
    never terminates. `cancelled`, `stale` and `skipped_by_concurrency` mean NO VERDICT for
    this SHA, not that it is bad.

    The verdict then comes from the tip -- but only once `sha` is an ancestor of it.
    An unrelated tip says nothing about this commit, and following one would report
    somebody else's result as this PR's.
    """
    try:
        tip = fetch_tip()
    except subprocess.CalledProcessError, OSError:
        return sha
    if tip != sha and is_ancestor(sha, tip):
        return tip
    return sha


def _has_only_no_verdict_conclusions(
    runs: list[CheckRun], required: AbstractSet[str]
) -> bool:
    """True when every required run that exists finished with no verdict.

    This is the trigger for following the tip. It deliberately returns False when no
    required run exists at all: that is a freshly-pushed SHA whose workflow has not
    registered, which resolves on its own and must not send the wait chasing the tip.
    """
    seen = [r for r in runs if r.name in required]
    return bool(seen) and all(r.no_verdict for r in seen)


def _cancelled_before_any_run_registered(
    runs: list[CheckRun], suites: list[CheckSuite], required: AbstractSet[str]
) -> bool:
    """True when no required run exists and CI already finished with no verdict.

    That covers a workflow suite for the SHA that already finished with no verdict and
    zero runs. Two merges seconds apart cancel the first one's CI workflow before its
    `prek` job registers a check-run, so the check-runs list never carries a required
    name. To `_has_only_no_verdict_conclusions` that is indistinguishable from a
    freshly-pushed SHA, and the wait would sit out its whole budget with the tip green
    the entire time. The check-suite is the record that survives: `completed cancelled`
    with `latest_check_runs_count == 0`. A suite still `queued` or `in_progress` is a
    run that may yet register, and is left alone.
    """
    if any(r.name in required for r in runs):
        return False
    return any(s.ended_without_a_run for s in suites)


def _no_verdict_will_ever_arrive(
    target: str,
    runs: list[CheckRun],
    fetch_suites: Callable[[str], list[CheckSuite]],
) -> bool:
    required = required_contexts()
    if _has_only_no_verdict_conclusions(runs, required):
        return True
    if any(r.name in required for r in runs):
        return False
    try:
        suites = fetch_suites(target)
    except urllib.error.URLError, TimeoutError, ValueError, OSError:
        return False
    return _cancelled_before_any_run_registered(runs, suites, required)


def _descendants(sha: str) -> list[str]:
    """The commits on origin/master's ancestry path after `sha`, nearest first.

    Empty when `sha` is the tip, is not on master, or git cannot answer. Runs through the same
    `lib.git` wrapper as `_fetch_tip`, for the reason `_is_ancestor` gives.
    """
    try:
        tip = _fetch_tip()
        out = git_stdout("rev-list", "--reverse", "--ancestry-path", f"{sha}..{tip}")
    except subprocess.CalledProcessError, OSError:
        return []
    return out.split()


def _push_was_dropped(
    runs: list[CheckRun], suites: list[CheckSuite], required: AbstractSet[str]
) -> bool:
    """True when GitHub Actions has registered nothing at all for the SHA.

    Only an Actions suite counts. Another app's suite (gitguardian, renovate) says nothing
    about whether CI was triggered. The caller applies `DROPPED_PUSH_GRACE_S`, since a fresh
    push looks the same for its first seconds.
    """
    if any(r.name in required for r in runs):
        return False
    return not any(s.from_actions for s in suites)


def descendant_verdict(
    sha: str,
    fetch: Callable[[str], list[CheckRun]] = fetch_check_runs,
    descendants: Callable[[str], list[str]] = _descendants,
) -> tuple[str, CIVerdict]:
    """(descendant, verdict) for the nearest descendant of `sha` whose CI has finished.

    Called only for a SHA GitHub never ran CI for. Asks about at most `DESCENDANT_LIMIT`
    commits, nearest first, skips the ones still pending, and stops at the first `pass` or
    `fail`. ("", "pending") when none has finished yet.
    """
    # A RED one ends the walk rather than being stepped over: a later green commit may hold
    # the fix the merge commit lacks, so its green says nothing about the tree deployed.
    # `wait` ends that case on CI_UNPROVEN, not on CI_RED: CI_RED's resume is a re-run, and
    # every re-run reads the same red.
    # DECIDED: the nearest finished descendant's verdict stands in for a merge commit GitHub
    # never ran CI for, because its run tested a tree that contains every change in the merge
    # commit, and the alternative is a landing no re-run converges.
    required = required_contexts()
    for candidate in descendants(sha)[:DESCENDANT_LIMIT]:
        verdict = verdict_for(candidate, fetch=fetch, required=required)
        if verdict is not CIVerdict.PENDING:
            return candidate, verdict
    return "", CIVerdict.PENDING


def promote_command(sha: str) -> str:
    """The dispatch that promotes `sha`; promote.yml's `render` refuses all but a 40-hex `sha`."""
    return (
        f"`gh workflow run promote.yml -R DanielH2018/server --ref master -f sha={sha}`"
    )


def _unproven(sha: str, why: str, fetch_tip: Callable[[], str]) -> tuple[int, str]:
    """The ending for a SHA GitHub never ran CI for, naming the two dispatches that end it."""
    try:
        tip = fetch_tip()
    except subprocess.CalledProcessError, OSError:
        tip = sha
    return CI_UNPROVEN, (
        f"{sha[:8]}: no verdict can arrive — GitHub never ran CI for it, and {why}. If the "
        f"master tip {tip[:8]} has no CI run, start one with "
        "`gh workflow run ci.yml --ref master`. A dispatched CI run starts no promotion, so "
        f"once the tip is green, promote it with {promote_command(tip)}"
    )


def _read_once[T](read: Callable[[str], list[T]]) -> Callable[[str], list[T]]:
    """`read`, remembering each SHA's answer. A read that raises is not remembered."""
    answers: dict[str, list[T]] = {}

    def once(sha: str) -> list[T]:
        if sha not in answers:
            answers[sha] = read(sha)
        return answers[sha]

    return once


def wait(
    sha: str,
    timeout_s: int,
    interval_s: int,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    fetch: Callable[[str], list[CheckRun]] = fetch_check_runs,
    fetch_suites: Callable[[str], list[CheckSuite]] = fetch_check_suites,
    descendants: Callable[[str], list[str]] = _descendants,
    fetch_tip: Callable[[], str] = _fetch_tip,
    read_quota: Callable[[str], object] = _read_quota,
    on_runs: Callable[[list[CheckRun]], None] = lambda runs: None,
) -> tuple[int, str]:
    """(`CI_*` code, message). Polls until pass/fail or the budget elapses.

    `on_runs` receives each poll's check-runs as they are read, so a caller can count them.

    A SHA with no Actions suite after `DROPPED_PUSH_GRACE_S` is a push GitHub dropped, and
    its verdict comes from `descendant_verdict` instead. The wait ends on CI_UNPROVEN when that
    descendant is red, or when none has a verdict by the deadline.

    A rate-limit refusal waits for the quota to free, within the budget, rather than polling
    again after `interval_s`. The wait reads the quota through `read_quota` as it goes, so it
    ends at the reset (`gh_rate_limit.sleep_until_reset`).

    Raises:
        RateLimitedError: GitHub refused a read for its rate under a zero budget, which has
            no time to wait the quota out; the one-poll caller sleeps `wait_s` itself.
    """
    fetch = _unless_rate_limited(fetch)
    fetch_suites = _unless_rate_limited(fetch_suites)
    started = clock()
    deadline = started + timeout_s
    target = sha
    while True:
        try:
            # One check-suites read per SHA per poll.
            suites_this_poll = _read_once(fetch_suites)
            try:
                runs = fetch(target)
            except urllib.error.URLError, TimeoutError, ValueError, OSError:
                runs = []
            on_runs(runs)
            verdict = verdict_for(
                target, lambda _s, _runs=runs: _runs, None, suites_this_poll
            )
            if verdict is CIVerdict.PASS:
                return CI_GREEN, f"{target[:8]}: CI green"
            if verdict is CIVerdict.FAIL:
                return CI_RED, f"{target[:8]}: CI RED"
            if _no_verdict_will_ever_arrive(target, runs, suites_this_poll):
                moved = resolve_sha(target)
                if moved != target:
                    print(
                        f"{target[:8]} has no verdict (cancelled/stale) — "
                        f"following the tip {moved[:8]}"
                    )
                    target = moved
                    continue
            now = clock()
            dropped = False
            if now - started >= DROPPED_PUSH_GRACE_S:
                try:
                    dropped = _push_was_dropped(
                        runs, suites_this_poll(target), required_contexts()
                    )
                except urllib.error.URLError, TimeoutError, ValueError, OSError:
                    pass
            if dropped:
                nearest, verdict = descendant_verdict(
                    target, fetch=fetch, descendants=descendants
                )
                if verdict is CIVerdict.PASS:
                    return CI_GREEN, (
                        f"{nearest[:8]}: CI green (GitHub never ran CI for {target[:8]}; "
                        f"{nearest[:8]} descends from it)"
                    )
                if verdict is CIVerdict.FAIL:
                    return _unproven(
                        target,
                        f"{nearest[:8]}, the nearest later commit with a verdict, is RED",
                        fetch_tip,
                    )
            if now >= deadline:
                if dropped:
                    return _unproven(
                        target,
                        f"no later master commit has a verdict after {timeout_s}s",
                        fetch_tip,
                    )
                stalled = ci_stall.note(
                    runs, required_contexts(), partial(suites_this_poll, target)
                )
                return (
                    CI_PENDING,
                    f"{target[:8]}: no verdict after {timeout_s}s{stalled}",
                )
            sleep(interval_s)
        except RateLimitedError as exc:
            if not timeout_s:
                raise
            left = deadline - clock()
            if left <= 0:
                return (
                    CI_PENDING,
                    f"{target[:8]}: no verdict after {timeout_s}s -- {exc}",
                )
            pause = max(1, min(exc.wait_s, int(left)))
            print(f"{target[:8]}: {exc}; polling again within {pause}s")
            gh_rate_limit.sleep_until_reset(exc.quota, pause, sleep, read_quota)
