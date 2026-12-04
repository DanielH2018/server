"""The calls a landing batch makes to GitHub: its branch, its run, its label.

`batch.py`, `batch_stack.py` and `batch_ahead.py` decide what a batch holds and when each PR
merges. This module is how they reach
GitHub for that: it builds the `queue/<PR>` branch one `merges` call a head, waits for the
branch's CI run, and sets and removes the label under which a PR's own run stands in for the
batch's. Every call goes through the landing's `Tools`, so the landing pushes nothing and the
same code serves both hosts.
"""

import subprocess

from deploy_tools import await_ci
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import say
from deploy_tools.land_lib.transitions import CHECKS
from lib.exit_codes import CI_GREEN, CI_PENDING, CI_RED
from lib.json_types import JsonValue, as_list, as_object

# The label a member carries while its own run stands in for the batch's (`ci.yml`'s `prove`).
LABEL = "landing-batch"
# The seconds the batch's one full run may take. A run can take 993 s under a saturated pool.
RUN_TIMEOUT_S = 2700

# What GitHub failing to answer looks like, for a call the batch makes.
GH_FAILED = (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError)


def api(ln: Landing, method: str, path: str, *fields: str, jq: str = "") -> JsonValue:
    """One call to this repository's REST API; the decoded answer, or None for no body."""
    args = ["api", "-X", method, f"repos/{{owner}}/{{repo}}/{path}"]
    for field in fields:
        args += ["-f", field]
    return ln.tools.gh_json(*args, *(["--jq", jq] if jq else []))


def merge_into(ln: Landing, branch: str, head: str, subject: str) -> str:
    """Merge `head` into `branch` on GitHub; the new tip, or "" when it does not merge."""
    try:
        merged = api(
            ln,
            "POST",
            "merges",
            f"base={branch}",
            f"head={head}",
            f"commit_message={subject}",
            jq="{sha}",
        )
    except subprocess.CalledProcessError as exc:
        if "HTTP 409" in (exc.stderr or ""):
            return ""
        raise
    # GitHub answers a head the branch already holds with no body.
    return str(as_object(merged, "a merge").get("sha") or "") if merged else ""


def drop_branch(ln: Landing, branch: str, may_be_gone: bool = False) -> None:
    """Delete `branch`, which closes its pull request.

    A failure is said, with the branch's name, unless `may_be_gone` allows for a branch that
    was never there.
    """
    try:
        api(ln, "DELETE", f"git/refs/heads/{branch}")
    except GH_FAILED as exc:
        if not may_be_gone:
            say(
                f"could not delete the batch's branch {branch} ({exc}); its pull request "
                "stays open until the branch is deleted"
            )


def cancel_runs(ln: Landing, commit: str) -> None:
    """Cancel each CI run on `commit` that has not completed.

    GitHub documents no cancel of a run when its pull request closes or its branch is
    deleted, so the landing cancels the run itself to free its runners. A cancelled run reads as no verdict for `commit`, never as red
    (`ci_verdict._CI_NO_VERDICT_CONCLUSIONS`). A run that completes before its cancel is
    left as it ended, and a cancel GitHub refuses is said: the run then ends by itself.
    """
    try:
        live = api(
            ln,
            "GET",
            f"actions/runs?head_sha={commit}&per_page=100",
            jq='[.workflow_runs[] | select(.status != "completed") | .id]',
        )
        for run in as_list(live, "gh api actions/runs"):
            try:
                api(ln, "POST", f"actions/runs/{run}/cancel")
            except subprocess.CalledProcessError as exc:
                if "HTTP 409" not in (exc.stderr or ""):
                    raise
    except GH_FAILED as exc:
        say(
            f"could not cancel the CI runs on {commit[:8]} ({exc}); they run to their end"
        )


def master_tip(ln: Landing) -> str:
    """The commit at master's tip."""
    ref = ln.read(
        lambda: api(ln, "GET", f"git/ref/heads/{BRANCH}", jq="{sha: .object.sha}"),
        "gh api git/ref",
    )
    return str(as_object(ref, BRANCH).get("sha") or "")


def master_tree(ln: Landing) -> tuple[str, str]:
    """The commit at master's tip and that commit's tree, from one read."""
    got = ln.read(
        lambda: api(ln, "GET", f"commits/{BRANCH}", jq="{sha, tree: .commit.tree.sha}"),
        "gh api commits",
    )
    tip = as_object(got, BRANCH)
    return str(tip.get("sha") or ""), str(tip.get("tree") or "")


def tree_of(ln: Landing, commit: str) -> str:
    """The tree of `commit`."""
    got = api(ln, "GET", f"git/commits/{commit}", jq="{tree: .tree.sha}")
    return str(as_object(got, "a commit").get("tree") or "")


def merges_onto(ln: Landing, branch: str, base: str, head: str) -> bool:
    """Whether `head` merges onto the commit `base` by itself.

    Builds `branch` for the one merge and deletes it. A failed call reads as merging, so the
    PR waits on as it did before rather than ending on a guess.
    """
    try:
        api(ln, "POST", "git/refs", f"ref=refs/heads/{branch}", f"sha={base}")
        try:
            api(
                ln,
                "POST",
                "merges",
                f"base={branch}",
                f"head={head}",
                "commit_message=conflict check",
            )
        finally:
            drop_branch(ln, branch, may_be_gone=True)
    except subprocess.CalledProcessError as exc:
        return "HTTP 409" not in (exc.stderr or "")
    except GH_FAILED:
        return True
    return True


def await_run(ln: Landing, tip: str) -> tuple[int, str]:
    """Wait for the batch's run on `tip`, at the poll of a landing that holds the turn.

    Returns:
        The seconds waited, and why the run is no green one, or "" when it is green.
    """
    waited = 0
    while True:
        try:
            rc, said = ln.tools.await_ci(tip, 0, ln.transitions.counter(CHECKS))
        except await_ci.RateLimitedError as exc:
            rc, said = CI_PENDING, str(exc)
        if rc == CI_GREEN:
            return waited, ""
        if rc == CI_RED:
            return waited, f"its run is red ({said})"
        if rc != CI_PENDING:
            return waited, said
        if waited >= RUN_TIMEOUT_S:
            return waited, f"its run gave no verdict in {waited}s ({said})"
        ln.tools.sleep(ln.opts.turn_poll)
        waited += ln.opts.turn_poll


def label(ln: Landing, pr: str) -> None:
    """Put the batch's label on `pr`, so the run its ready flip starts skips every job."""
    api(ln, "POST", f"issues/{pr}/labels", f"labels[]={LABEL}")


def full_run(ln: Landing, pr: str) -> None:
    """Take the label off `pr`, and give it a full CI run if it was marked ready.

    A PR that was marked ready under the label has a run that skipped every job. Converting
    it to draft and back starts a run with no label, which runs them all, so no later
    landing merges the PR on the skipped one.
    """
    try:
        api(ln, "DELETE", f"issues/{pr}/labels/{LABEL}")
        now = api(ln, "GET", f"pulls/{pr}", jq="{state, draft}")
        seen = as_object(now, "a pull request")
        if seen.get("state") != "open" or seen.get("draft") is not False:
            return
        ln.tools.gh("pr", "ready", "--undo", pr)
        ln.tools.gh("pr", "ready", pr)
        say(
            f"PR #{pr} gets a full run: converted it to draft and back without the label"
        )
    except GH_FAILED as exc:
        say(
            f"could not give PR #{pr} a full run ({exc}); remove its {LABEL} label and "
            f"convert it to draft and back before it lands"
        )


def merge_commit(ln: Landing) -> str:
    """The commit `ln`'s PR merged as; "" when GitHub does not read it as merged."""
    got = ln.read(
        lambda: api(
            ln, "GET", f"pulls/{ln.opts.pr}", jq="{merged, sha: .merge_commit_sha}"
        ),
        f"gh api pulls/{ln.opts.pr}",
    )
    pull = as_object(got, "a pull request")
    return str(pull.get("sha") or "") if pull.get("merged") is True else ""
