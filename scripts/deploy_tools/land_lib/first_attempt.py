"""The record of a PR's landing attempts, and what the PR's commits said at the first one.

Every landing posts a `homelab/landing-attempt/<pr>` commit status on the PR's head before it
does anything else. GitHub stamps the status's time and offers no call that edits or deletes
one, so whoever pushes to the PR can add a later record but cannot move the first. The head's
SHA fixes the commit messages the PR held then.

`messages` reads the record back. It asks for the statuses of every head the branch ever had,
from GitHub's activity log, because a force-push takes the first attempt's head out of the PR's
commits. The log and the statuses both outlive the branch.
"""

from datetime import datetime
from typing import NamedTuple
from urllib.parse import quote

from deploy_tools.land_lib import gh_read
from deploy_tools.land_lib.landing import BRANCH, Landing
from lib import host_modules
from lib.json_types import JsonValue, as_list, as_object, as_object_list
from ci_verdict import parse_commit_statuses

CONTEXT = "homelab/landing-attempt"
_NO_COMMIT = "0" * 40


class _Attempt(NamedTuple):
    at: datetime
    head: str


def _context(ln: Landing) -> str:
    return f"{CONTEXT}/{ln.opts.pr}"


def record(ln: Landing) -> None:
    """Post this attempt's status on the PR's head, or die before the landing does anything.

    An attempt with no record would let the next one pass as the first. A re-run of a merged
    PR stamps the merge here, so a stop at any later point still names a re-run.
    """
    pr = ln.view("headRefOid,state")
    if pr.get("state") == "MERGED":
        ln.ledger.t_merged = ln.tools.clock()
    head = pr.get("headRefOid")
    if not head:
        ln.die("could not read the PR's head to record this landing attempt", 1)

    def post() -> None:
        ln.tools.gh(
            "api",
            "-X",
            "POST",
            f"repos/{{owner}}/{{repo}}/statuses/{head}",
            "-f",
            "state=success",
            "-f",
            f"context={_context(ln)}",
            "-f",
            "description=land.sh started a landing attempt at this head",
        )

    try:
        # A repeated post only adds a later record.
        ln.read(post, f"landing attempt status on {head[:9]}")
    except gh_read.GhReadFailed as exc:
        ln.die(
            f"could not record this landing attempt on {head[:9]} ({exc}); re-run this",
            1,
            cause=ln.rerun_cause(exc),
        )


def messages(ln: Landing) -> str:
    """Every commit message the PR held at its first recorded landing attempt.

    Raises:
        gh_read.GhReadFailed: GitHub did not answer, after `gh_read`'s retries and waits.
        ValueError: no attempt is recorded, or GitHub's answer is malformed or incomplete.
    """
    attempts = [a for head in _heads(ln) for a in _attempts(ln, head)]
    if not attempts:
        raise ValueError("no landing attempt is recorded on any head of its branch")
    head = min(attempts).head
    label = f"the commits at {head[:9]}"
    url = f"repos/{{owner}}/{{repo}}/compare/{BRANCH}...{head}?per_page=100"
    wanted = "{total: .total_commits, messages: [.commits[].commit.message]}"
    held = as_object(
        ln.read(lambda: ln.tools.gh_json("api", url, "--jq", wanted), label), label
    )
    found = as_list(held.get("messages"), label)
    if held.get("total") != len(found):
        raise ValueError(f"GitHub listed only {len(found)} of {label}")
    return "\n\n".join(str(message) for message in found)


def _entries(ln: Landing, url: str, label: str) -> list[JsonValue]:
    """Every entry of a paginated REST listing."""
    pages = ln.read(
        lambda: ln.tools.gh_json("api", "--paginate", "--slurp", url), label
    )
    return [entry for page in as_list(pages, label) for entry in as_list(page, label)]


def _heads(ln: Landing) -> set[str]:
    """Every head the PR's branch has had."""
    branch = ln.read_view("headRefName").get("headRefName", "")
    label = f"the activity log of {branch}"
    ref = quote(f"refs/heads/{branch}", safe="/")
    url = f"repos/{{owner}}/{{repo}}/activity?ref={ref}&per_page=100"
    log = as_object_list(_entries(ln, url, label), label)
    # Newest first, so a log cut short lacks the creation, and maybe the first attempt's head.
    if not log or log[-1].get("activity_type") != "branch_creation":
        raise ValueError(f"{label} does not reach back to the branch's creation")
    return {str(entry.get("after")) for entry in log} - {_NO_COMMIT}


def _attempts(ln: Landing, head: str) -> list[_Attempt]:
    """This PR's landing attempts recorded on `head`."""
    url = f"repos/{{owner}}/{{repo}}/commits/{head}/statuses?per_page=100"
    statuses = parse_commit_statuses(_entries(ln, url, f"the statuses of {head[:9]}"))
    return [_Attempt(s.updated_at, head) for s in statuses if s.context == _context(ln)]
