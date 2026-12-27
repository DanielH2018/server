"""The checks on a Renovate PR that both landers make, on what GitHub and Docker Hub answer.

`land_renovate_pr.py` lands the server repository's PRs and `land_dotfiles_pr.py` the dotfiles
repository's. Each adds its own checks to these. Stdlib only, like the rest of the agent.
"""

import json
import re
from collections.abc import Callable

from agent_toolbox import AgentTools
from renovate_floor import TagPush, parse_tag_push
from renovate_identity import BRANCH_PREFIX, GH_AUTHOR, PayloadError, RenovatePR

# The login whose approval of the head lets a lander land a PR that needs one.
APPROVER = "DanielH2018"
# The exit code of a refusal before any merge, which the lander units count as a success.
REFUSED_EXIT = 3
# A refusal is one line of a Discord digest, which holds 2000 characters.
REASONS_SHOWN = 3
PR_FIELDS = (
    "number,author,isCrossRepository,baseRefName,state,headRefName,headRefOid,files"
)
SHA = re.compile(r"[0-9a-f]{40}")
_PR_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
_VERDICT_STATES = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")


def pr_number(arg: str) -> int | None:
    """`arg` as a PR number, or None for anything but a plain positive integer."""
    return int(arg) if _PR_NUMBER.fullmatch(arg) else None


def read_pr(tools: AgentTools, repo: str, number: int) -> dict | None:
    """The PR's `PR_FIELDS`, or None when GitHub's answer cannot be read."""
    rc, out = tools.run(
        ["gh", "pr", "view", str(number), "--repo", repo, "--json", PR_FIELDS]
    )
    try:
        pr = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        return None
    return pr if isinstance(pr, dict) else None


def read_api(tools: AgentTools, path: str) -> list[dict] | None:
    """Every entry of the REST listing at `path`, across all pages, or None on a failed read."""
    rc, out = tools.run(["gh", "api", "--paginate", "--slurp", path])
    try:
        pages = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        return None
    if not isinstance(pages, list) or not all(isinstance(p, list) for p in pages):
        return None
    entries = [entry for page in pages for entry in page]
    return entries if all(isinstance(e, dict) for e in entries) else None


def read_tag_push(tools: AgentTools) -> Callable[[str], TagPush]:
    """A reader of what Docker Hub serves for a `python` tag, raising ValueError on any failure."""

    def read(tag: str) -> TagPush:
        url = f"https://hub.docker.com/v2/repositories/library/python/tags/{tag}"
        rc, out = tools.run(["curl", "-fsS", "--max-time", "30", url])
        if rc != 0:
            raise ValueError(f"Docker Hub's answer could not be read (curl exit {rc})")
        return parse_tag_push(out)

    return read


def shape_problems(pr: dict, base: str) -> list[str]:
    """Why `pr` is not an open Renovate PR into `base` from this repository; empty when it is.

    A token with pull-request write can retarget a base, so the base is checked too. The title is
    never read, because a session may be able to edit it.
    """
    try:
        renovate = RenovatePR.from_gh(pr)
    except PayloadError as exc:
        return [f"GitHub's answer does not parse as a PR: {exc}"]
    reasons = []
    if not renovate.is_renovate:
        reasons.append(f"its author is not {GH_AUTHOR}")
    if pr.get("isCrossRepository") is not False:
        reasons.append("its head branch is not in this repository")
    if pr.get("baseRefName") != base:
        reasons.append(f"its base is not {base}")
    if pr.get("state") != "OPEN":
        reasons.append("it is not open")
    if not renovate.on_renovate_branch:
        reasons.append(f"its head branch is not {BRANCH_PREFIX}...")
    if not SHA.fullmatch(pr.get("headRefOid") or ""):
        reasons.append("GitHub returned no head SHA to pin the landing to")
    return reasons


def approved(reviews: list[dict], head: str) -> bool:
    """Whether `APPROVER`'s latest verdict approves `head`.

    `land_lib/policy.py:approval_problem` rules the same way for land.sh, ties included.
    """
    verdicts = [
        (
            review.get("submitted_at") or "",
            review.get("state") == "APPROVED" and review.get("commit_id") == head,
        )
        for review in reviews
        if (review.get("user") or {}).get("login") == APPROVER
        and review.get("state") in _VERDICT_STATES
    ]
    if not verdicts:
        return False
    latest = max(at for at, _ in verdicts)
    return all(approves for at, approves in verdicts if at == latest)


def why_approval(reasons: list[str]) -> str:
    """The first `REASONS_SHOWN` of `reasons` as one line, with a count of the rest."""
    shown = "; ".join(reasons[:REASONS_SHOWN])
    more = len(reasons) - REASONS_SHOWN
    return f"{shown}; and {more} more" if more > 0 else shown


def unmerged(tools: AgentTools, repo: str, number: int) -> bool:
    """Whether GitHub's REST API reports PR `number` not merged; False when the read fails.

    REST, because the refusal this tells apart is often GraphQL's quota running out, and the
    two quotas are separate. A lander merges the PR itself, so once it gives up nothing merges it.
    """
    rc, out = tools.run(["gh", "api", f"repos/{repo}/pulls/{number}"])
    try:
        pr = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        return False
    return isinstance(pr, dict) and pr.get("merged") is False
