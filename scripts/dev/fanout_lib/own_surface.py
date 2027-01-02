"""Which batch PRs an unattended landing leaves for a person.

`pr_problems` is the PR half of the rule. `autoland.problems` adds the review record's half for
the ruling `place status` shows, and a review pipeline asks it before it lands its own draft
(`review_ci.pipeline_lands`). Neither reads the approval list the agent user's lander holds a PR
for: that lander refuses such a PR itself. A path under `OWN_PATHS` holds the PR, and so does a
renamed file.
"""

from dev.fanout_lib import operator_hold
from dev.fanout_lib.account import account_of_branch
from dev.fanout_lib.pr_hold import FREE, Hold, Reason
from dev.fanout_lib.target import branch_name

OWN_SURFACE = "it changes the lander's own surface: "
# The branch a server batch's PR lands onto.
BASE = "master"
# gh returns at most this many changed files, so a PR at the cap may hide a path past it.
FILE_CAP = 100
# The `gh pr view --json` fields `pr_problems` reads.
PR_FIELDS = "headRefName,headRefOid,baseRefName,body,author,files,isCrossRepository"
# Paths whose change widens what the lander may do, or that the landing path imports; a PR touching
# one is left for a person. `scripts/deploy_tools/` is the whole tree because land.sh imports all of
# it.
OWN_PATHS = (
    "scripts/deploy_tools/",
    "scripts/lib/",
    "scripts/dev/fanout",
    ".github/",
    ".claude/",
    "hosts/components/claude-code/",
    "secrets/",
    "pyproject.toml",
    "uv.lock",
    "uv.toml",
    ".python-version",
)


def pr_problems(pr: dict, batch: str, review_ask: str = "") -> Hold:
    """Why batch `batch`'s PR may not land unattended; nothing holds one that may.

    A PR that waits on the operator says so first (`operator_hold.first`).

    `pr` is the PR as `gh pr view --json` reads `PR_FIELDS`. `review_ask` is the review
    record's `operator_ask`; it and the body go to `operator_hold.hold`.
    """
    body = pr.get("body")
    waits = operator_hold.hold(body if isinstance(body, str) else None, review_ask)
    return operator_hold.first(waits, _rule_hold(pr, batch))


def _rule_hold(pr: dict, batch: str) -> Hold:
    """Why the PR's branch, author or files hold it. First reason wins."""
    if pr.get("isCrossRepository") or pr.get("baseRefName") != BASE:
        return Hold(f"the PR does not target {BASE} from this repo")
    branch = str(pr.get("headRefName") or "")
    account = account_of_branch(branch)
    if account is None or branch != branch_name(batch, account):
        return Hold(f"the head branch is '{branch}', not the batch's")
    if (pr.get("author") or {}).get("login") != account.author:
        return Hold(f"the author is not {account.author}")
    files = [str(f.get("path") or "") for f in pr.get("files") or []]
    if len(files) >= FILE_CAP:
        return Hold(
            f"it changes {len(files)} files, at the listing cap", Reason.LANDER_SURFACE
        )
    own = [f for f in files if f.startswith(OWN_PATHS)]
    if own:
        return Hold(f"{OWN_SURFACE}{', '.join(own[:3])}", Reason.LANDER_SURFACE)
    renamed = [
        f"{f.get('path')} (renamed)"
        for f in pr.get("files") or []
        if f.get("changeType") == "RENAMED"
    ]
    if renamed:
        return Hold(f"{OWN_SURFACE}{', '.join(renamed[:3])}", Reason.LANDER_SURFACE)
    return FREE
