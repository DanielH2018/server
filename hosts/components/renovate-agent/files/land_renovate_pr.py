#!/usr/bin/env python3
"""Land one Renovate PR for the unattended agent, on checks the agent cannot influence.

The agent's session runs as its own Unix user on a repo-scoped GitHub token that cannot write
repository contents, so it cannot merge. It asks for a landing by starting
`renovate-agent-land@<n>.service`, which polkit lets that user start and which runs this as the
operator's user. Every input here is read from GitHub with the operator's token or from the
operator's primary checkout, and Docker Hub dates a base image's digest. Nothing comes from a
file the session can write.

A PR is landed only when all of these hold:

- GitHub names `app/renovate` as its author, which no edit to the PR can change.
- Its head branch is in this repository and named `renovate/...`, and its base is `master`.
  A token with pull-request write can retarget a base, so the base is checked too.
- It is open.
- Its branch carries no `k8s_autodeploy-false` slug, and no changed path sits under a k8s role
  the denylist names. The title is never read, because the session can edit it.
- It changes no shared variables file: nothing under `estate/`, and no
  `k8s/vars.yml`, `hosts/vars.yml` or `hosts/<host>/vars.yml`. A pin there, such as
  `k8s_alpine_image`, reaches every role that reads it, denylisted ones included, and no path
  check can see which those are. An interactive session lands that class.
- Its `renovate/stability-days` status, when it carries one, reads success and was posted by
  `renovate[bot]`. GitHub's auto-merge waits only on the required checks, so this check holds
  back a PR whose status pends, and DanielClaudeBot's write access can post a status. A passed
  status is no proof of a wait for a digest that `timestamp-optional` covers.

Then `land.sh` runs as an interactive session would run it, pinned to the head SHA these checks
read, and only its `VERDICT:` line is written where the session can read it. land.sh also needs
the operator's approval of that head when the PR changes a path on the T2 approval floor
other than by a digest-only image bump or a routine change (`renovate_floor.py:Routine`), or when
anyone but `renovate[bot]` pushed to its branch. A refusal for want of that approval says why the
PR needs it.
Stdlib only, like the rest of the agent.

Usage: land_renovate_pr.py <pr-number>

Started as `renovate-agent-land@<pr-number>.service`, never by hand. Reads the PR with
`gh`, the denylist from `scripts/dev/k8s_autodeploy_counts.py --denylist` in the checkout, and
the environment RENOVATE_AGENT_REPO (default DanielH2018/server) and RENOVATE_AGENT_REPO_DIR
(default /home/ubuntu/server). Writes the outcome to
/var/lib/renovate-agent-land/<pr-number>.verdict.
A refusal before any merge writes a line that starts with `REFUSED: `, which tells the runner
that it may land the next PR. Two refusals count: the lander's own, and a land.sh `refused` on
a PR GitHub reports unmerged. When land.sh's `LAND-RESULT:` line gives that refusal the cause
`head-stale`, the line starts with `REFUSED: stale base at <head>: ` instead, which tells the
runner that a rebuilt branch may land. The cause `checkout-behind` gives a line that starts with
`REFUSED: landing code behind <commit> at <head>: `, which tells the runner that the same head may
land once the primary checkout carries `<commit>`. A land.sh crash also prints `refused`, but its traceback keeps
land.sh's own line and exit 1.
Exit codes: land.sh's own on a landing, 64 for an argument that is not a PR number, 3 for a
refusal before any merge. The unit lists 3 in `SuccessExitStatus=`, so a refusal leaves it
inactive rather than failed and `SystemdUnitsFailed` pages only for a landing that went wrong.
"""

import json
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append("/usr/lib/homelab")
from agent_toolbox import BEHIND, REFUSED, STALE, TOOLS, AgentTools, log
from ci_verdict import parse_commit_statuses
from host_lib import atomic_write
from renovate_floor import (
    FLOOR_FILE,
    Routine,
    TagPush,
    floor_hits,
    pusher_problem,
    read_floor,
    soak_passed,
    soak_problem,
    parse_tag_push,
)
from renovate_identity import BRANCH_PREFIX, GH_AUTHOR, PayloadError, RenovatePR

# The login whose approval of the head lets land.sh land a PR the floor check flags.
APPROVER = "DanielH2018"
BASE = "master"
DENIED_SLUG = "k8s_autodeploy-false"
# `--frozen`: a rewritten uv.lock would dirty the primary checkout, which parks
# `homelab-checkout-sync`.
DENYLIST_ARGV = (
    "uv",
    "run",
    "--frozen",
    "python",
    "scripts/dev/k8s_autodeploy_counts.py",
    "--denylist",
)
RESULTS_DIR = "/var/lib/renovate-agent-land"
# The exit code of a refusal before any merge, which the unit counts as a success.
REFUSED_EXIT = 3
# A refusal is one line of a Discord digest, which holds 2000 characters.
REASONS_SHOWN = 3
# gh returns at most 100 changed files, so a PR at the cap may hide a denied path past it.
FILE_CAP = 100
# land.sh waits on the PR's CI, the merge, master CI, the promotion and the health gate.
# The unit's TimeoutStartSec sits above this plus its flock wait, so the script reports a
# timeout before systemd kills it mid-deploy.
# LAND_DEADLINE's 41460 plus the 22200 LAND_WINDOW_GRACE the reboot window may add.
LAND_TIMEOUT_S = 63660
PR_FIELDS = (
    "number,author,isCrossRepository,baseRefName,state,headRefName,headRefOid,files"
)
# ADR-0042's variables files.
VARS_FILE = re.compile(r"^(?:estate/|k8s/vars\.yml$|hosts/(?:[^/]+/)?vars\.yml$)")
_PR_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
_SHA = re.compile(r"[0-9a-f]{40}")
_K8S_ROLE = re.compile(r"^k8s/roles/([^/]+)/")
_VERDICT = re.compile(r"^VERDICT: .*$", re.MULTILINE)
_CAUSE = re.compile(r"^LAND-RESULT: .*\bcause=(\S+)", re.MULTILINE)
_NEEDS = re.compile(r"^LAND-RESULT: .*\bneeds=([0-9a-f]{40})\b", re.MULTILINE)
_ROLE_LIST = re.compile(r"[a-z0-9_-]+(?:,[a-z0-9_-]+)*")
# land.py prints `VERDICT: refused` for a crash too, then re-raises, so a traceback follows it.
TRACEBACK = "Traceback (most recent call last):"


def pr_number(arg: str) -> int | None:
    """`arg` as a PR number, or None for anything but a plain positive integer."""
    return int(arg) if _PR_NUMBER.fullmatch(arg) else None


def denied_roles(output: str) -> frozenset[str] | None:
    """The k8s roles `DENYLIST_ARGV` printed, or None when its output holds no list.

    An empty list does not mean "nothing is denied", so a caller refuses rather than landing
    past it. The list is the first line and nothing else counts, because any later line read as
    role names would drop a denied role.
    """
    first = output.split("\n", 1)[0]
    return frozenset(first.split(",")) if _ROLE_LIST.fullmatch(first) else None


def refusals(pr: dict, denied: frozenset[str]) -> list[str]:
    """Every reason `pr` may not be landed unattended. An empty list means land it."""
    try:
        renovate = RenovatePR.from_gh(pr)
    except PayloadError as exc:
        return [f"GitHub's answer does not parse as a PR: {exc}"]
    reasons = []
    if not renovate.is_renovate:
        reasons.append(f"its author is not {GH_AUTHOR}")
    if pr.get("isCrossRepository") is not False:
        reasons.append("its head branch is not in this repository")
    if pr.get("baseRefName") != BASE:
        reasons.append(f"its base is not {BASE}")
    if pr.get("state") != "OPEN":
        reasons.append("it is not open")
    if not renovate.on_renovate_branch:
        reasons.append(f"its head branch is not {BRANCH_PREFIX}...")
    if DENIED_SLUG in renovate.head_ref:
        reasons.append(f"its head branch carries {DENIED_SLUG}")
    if not _SHA.fullmatch(pr.get("headRefOid") or ""):
        reasons.append("GitHub returned no head SHA to pin the landing to")
    paths = sorted({f.get("path", "") for f in pr.get("files") or []})
    if any(VARS_FILE.match(path) for path in paths):
        reasons.append("it changes a variables file, which can reach a denylisted role")
    if not paths or len(paths) >= FILE_CAP:
        reasons.append(f"its changed-file list is empty or at gh's {FILE_CAP}-file cap")
    for path in paths:
        match = _K8S_ROLE.match(path)
        if match and match.group(1) in denied:
            reasons.append(
                f"{path} is in {match.group(1)}, which declares k8s_autodeploy: false"
            )
    return reasons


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


def approval_reasons(
    files: list[dict],
    events: list[dict],
    head: str,
    floor: tuple[str, ...],
    routine: Routine,
) -> list[str]:
    """Why the PR needs the operator's approval of `head`; empty when it lands without."""
    reasons = routine.problems(files, floor_hits(files, floor))
    pushers = pusher_problem(events, head)
    if pushers:
        reasons.append(pushers)
    return reasons


def read_both(
    tools: AgentTools, repo: str, head: str
) -> Callable[[str], tuple[str, str]]:
    """A reader of a repo path's text at the PR's merge base with `BASE` and at `head`.

    The merge base, because the PR changes what differs from it and not from `BASE`'s tip. The
    reader raises ValueError on any failed read.
    """

    def get(*argv: str) -> str:
        rc, out = tools.run(["gh", "api", *argv])
        if rc != 0:
            raise ValueError(f"gh api {argv[-1]} exited {rc}")
        return out

    def read(path: str) -> tuple[str, str]:
        compare = f"repos/{repo}/compare/{BASE}...{head}"
        base = get("--jq", ".merge_base_commit.sha", compare).strip()
        if not _SHA.fullmatch(base):
            raise ValueError("GitHub named no merge base")
        raw = ("-H", "Accept: application/vnd.github.raw+json")
        contents = f"repos/{repo}/contents/{path}?ref="
        return get(*raw, contents + base), get(*raw, contents + head)

    return read


def read_tag_push(tools: AgentTools) -> Callable[[str], TagPush]:
    """A reader of what Docker Hub serves for a `python` tag, raising ValueError on any failure."""

    def read(tag: str) -> TagPush:
        url = f"https://hub.docker.com/v2/repositories/library/python/tags/{tag}"
        rc, out = tools.run(["curl", "-fsS", "--max-time", "30", url])
        if rc != 0:
            raise ValueError(f"Docker Hub's answer could not be read (curl exit {rc})")
        return parse_tag_push(out)

    return read


def why_approval(reasons: list[str]) -> str:
    """The first `REASONS_SHOWN` of `reasons` as one line, with a count of the rest."""
    shown = "; ".join(reasons[:REASONS_SHOWN])
    more = len(reasons) - REASONS_SHOWN
    return f"{shown}; and {more} more" if more > 0 else shown


def land_argv(land: str, number: int, head: str, approve: bool) -> list[str]:
    """The land.sh command, pinned to `head` and needing `APPROVER`'s approval when `approve`."""
    env = ["env", f"LAND_REQUIRE_HEAD={head}"]
    if approve:
        env += ["LAND_REQUIRE_APPROVAL=1", f"LAND_APPROVER={APPROVER}"]
    return [*env, land, "--pr", str(number), "--arm-merge", "--await-merge"]


def verdict_line(output: str) -> str:
    """The last `VERDICT:` line land.sh printed, or a stand-in when it printed none."""
    found = _VERDICT.findall(output)
    return found[-1] if found else "VERDICT: none (land.sh printed no verdict line)"


def refusal_mark(output: str, head: str) -> str:
    """How the verdict line of a landing that merged nothing starts, from land.sh's `output`.

    The runner retries on `STALE` and on `BEHIND`. The causes are `Cause` members in
    `scripts/deploy_tools/land_lib/outcome.py`. The commit `BEHIND` names is the newest one on
    master that changed landing code, which land.sh prints as `needs`.
    """
    cause = _CAUSE.findall(output)[-1:]
    if cause == ["head-stale"]:
        return f"{STALE}{head}: "
    needs = _NEEDS.findall(output)[-1:]
    if cause == ["checkout-behind"] and needs:
        return f"{BEHIND}{needs[0]} at {head}: "
    return REFUSED


def unmerged(tools: AgentTools, repo: str, number: int) -> bool:
    """Whether GitHub's REST API reports PR `number` not merged; False when the read fails.

    REST, because the refusal this tells apart is often GraphQL's quota running out, and the
    two quotas are separate. land.sh merges the PR itself, so once it exits nothing merges it.
    """
    rc, out = tools.run(["gh", "api", f"repos/{repo}/pulls/{number}"])
    try:
        pr = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        return False
    return isinstance(pr, dict) and pr.get("merged") is False


def main(
    argv: list[str],
    tools: AgentTools = TOOLS,
    results_dir: str = RESULTS_DIR,
    floor_file: str = FLOOR_FILE,
) -> int:
    """Check PR `argv[1]`, land it if every check passes, and record the outcome.

    Returns land.sh's exit code, 64 for a malformed argument and `REFUSED_EXIT` for a refusal
    before any merge, land.sh's `refused` on a PR still unmerged included. The result file is
    overwritten before anything else runs, so the session never reads an earlier landing's
    verdict as this one's.
    """
    number = pr_number(argv[1]) if len(argv) == 2 else None
    if number is None:
        print(
            f"land_renovate_pr.py: error: {argv[1:]!r} is not a PR number",
            file=sys.stderr,
        )
        return os.EX_USAGE
    result = os.path.join(results_dir, f"{number}.verdict")
    atomic_write(result, "PENDING\n")
    repo = os.environ.get("RENOVATE_AGENT_REPO", "DanielH2018/server")
    # The unit always sets RENOVATE_AGENT_REPO_DIR; the default is the operator's checkout,
    # because this file ships to the host and has no repo to derive one from.
    repo_dir = os.environ.get("RENOVATE_AGENT_REPO_DIR", "/home/ubuntu/server")

    def refuse(reason: str) -> int:
        log(f"PR #{number} refused: {reason}")
        atomic_write(result, f"{REFUSED}{reason}\n")
        return REFUSED_EXIT

    rc, out = tools.run(list(DENYLIST_ARGV), cwd=repo_dir)
    if rc != 0:
        return refuse(f"k8s_autodeploy_counts.py --denylist exited {rc}")
    denied = denied_roles(out)
    if denied is None:
        return refuse("k8s_autodeploy_counts.py --denylist printed no list")
    rc, out = tools.run(
        ["gh", "pr", "view", str(number), "--repo", repo, "--json", PR_FIELDS]
    )
    try:
        pr = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        pr = None
    if not isinstance(pr, dict):
        return refuse(f"cannot read the PR from GitHub (gh exit {rc})")
    reasons = refusals(pr, denied)
    if reasons:
        return refuse("; ".join(reasons))
    head = pr["headRefOid"]
    statuses = read_api(tools, f"repos/{repo}/commits/{head}/statuses?per_page=100")
    files = read_api(tools, f"repos/{repo}/pulls/{number}/files?per_page=100")
    events = read_api(
        tools,
        f"repos/{repo}/activity?ref=refs/heads/{pr['headRefName']}&per_page=100",
    )
    if statuses is None or files is None or events is None:
        return refuse("cannot read the head's statuses, files or branch activity")
    commit_statuses = parse_commit_statuses(statuses)
    soak = soak_problem(commit_statuses)
    if soak:
        return refuse(soak)
    try:
        floor = read_floor(floor_file)
    except (OSError, ValueError) as exc:
        return refuse(f"the T2 approval floor is unusable: {exc}")
    routine = Routine(
        read_both(tools, repo, head),
        datetime.now(UTC),
        soak_passed(commit_statuses),
        read_tag_push(tools),
    )
    approval = approval_reasons(files, events, head, floor, routine)
    land = os.path.join(repo_dir, "scripts", "deploy_tools", "land.sh")
    if approval:
        log(
            f"PR #{number} needs {APPROVER}'s approval of {head[:8]}: {'; '.join(approval)}"
        )
    else:
        log(f"PR #{number} passed every check; landing {head[:8]}")
    rc, out = tools.run(
        land_argv(land, number, head, bool(approval)),
        cwd=repo_dir,
        timeout=LAND_TIMEOUT_S,
    )
    print(out, flush=True)
    verdict = verdict_line(out)
    atomic_write(result, verdict + "\n")
    if (
        rc != 0
        and verdict.startswith("VERDICT: refused ")
        and TRACEBACK not in out
        and unmerged(tools, repo, number)
    ):
        log(f"PR #{number} refused by land.sh before any merge")
        why = f" Needs approval: {why_approval(approval)}" if approval else ""
        mark = refusal_mark(out, head)
        atomic_write(result, f"{mark}{verdict}{why}\n")
        return REFUSED_EXIT
    return rc


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    sys.exit(main(sys.argv))
