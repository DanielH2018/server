#!/usr/bin/env python3
"""Report the branches on origin that nothing holds, idle for a week or more.

`delete_branch_on_merge` deletes a branch only when its PR merges, and the worktree sweep never
deletes a remote branch. A branch pushed without a PR, or the head of a PR closed unmerged,
therefore stays on GitHub until someone notices it. This report names each such branch, its
idle days, and the issues its fan-out batch name carries, so a person or a batch can choose
between a PR and a delete. It deletes nothing.

A branch is held, and never reported, when an open PR has it as its head, when a claim in the
findings register names it, when a claim covers an issue its batch name carries, or when
Renovate's Dependency Dashboard names it, which is how Renovate holds a branch back. A fan-out
batch's issues are claimed under the orchestrator's branch, not the batch's own, so only the
issue number joins a batch branch to its claim. `held_branches.py` owns the readers of the open
PRs and the claims. A register that cannot be read fails the report, because an unread register
would report every branch it holds. When the dashboard cannot be read, no `renovate/*` branch is
judged, and the report lists the others and then fails. The default branch is never reported.

A branch's idle time is the age of its tip commit's committer date, read from the
remote-tracking refs after one `git fetch --prune origin`. The default branch is origin's
`HEAD`, which `git remote set-head origin --auto` reads first, because a CI checkout has none.

`.github/workflows/stale-branches.yml` runs the report weekly. Its non-zero exit fails that
run, and `scheduled_report.py` keeps one issue listing the branches open until a run finds none.

Usage:
    uv run python scripts/dev/stale_branches.py
    uv run python scripts/dev/stale_branches.py --names   # one branch name per line

Exit codes: 0 no stale branch; 1 the report names at least one stale branch; 75 the open
PRs, the claims or origin's branches could not be read, so nothing was judged, or the
Dependency Dashboard could not be read, so no `renovate/*` branch was.
"""

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from lib.fanout_branch import batch_issues
from dev.held_branches import Claim, claims, open_pr_heads
from lib.cli_help import ArgumentParser
from lib.exit_codes import (
    FAILED,
    OK,
    TEMP_FAIL,
)
from lib.gh import gh
from lib.git import git
from lib import host_modules
from lib.repo_paths import REPO
from lib.worktrees import primary_checkout

from renovate_identity import is_renovate_login, login

IDLE_DAYS = 7
_DAY_S = 86400
RENOVATE_PREFIX = "renovate/"
# Renovate's own title for the issue it rewrites on every run. The github-checks component's
# `renovate_dashboard.py` holds its own copy, because that module is not on a script's path.
DASHBOARD_TITLE = "Dependency Dashboard"
# `<verb>-branch=renovate/...`, for any verb: Renovate emits more section markers than one, and an
# unmatched one would report every branch in its section. The slug ends at whitespace or at the
# `-->` closing the HTML comment, never at `)`: a `(manual — ...)` group puts a parenthesised
# suffix in the slug itself.
DASHBOARD_BRANCH = re.compile(r"[a-z-]+-branch=(renovate/\S+?)(?=\s|-->|$)")


@dataclass(frozen=True)
class Branch:
    """One branch on origin and the committer time of its tip, in epoch seconds."""

    name: str
    tip_time: int


@dataclass(frozen=True)
class Stale:
    """A reported branch: its name, whole days since its tip commit, and its batch's issues."""

    name: str
    idle_days: int
    issues: tuple[int, ...]


def stale(
    branches: Iterable[Branch],
    default: str,
    held: set[str],
    claimed_issues: set[int],
    now: float,
) -> list[Stale]:
    """The branches nothing holds whose tip is at least `IDLE_DAYS` old, by name.

    Args:
        branches: every branch on origin.
        default: origin's default branch, never reported.
        held: the branches an open PR or a claim names.
        claimed_issues: the issues an open claim covers; a batch branch carrying one is held.
        now: the epoch time the ages are measured at.
    """
    return [
        Stale(b.name, int((now - b.tip_time) // _DAY_S), batch_issues(b.name))
        for b in sorted(branches, key=lambda b: b.name)
        if b.name != default
        and b.name not in held
        and not claimed_issues.intersection(batch_issues(b.name))
        and now - b.tip_time >= IDLE_DAYS * _DAY_S
    ]


def dashboard_branches(issues: list[dict]) -> set[str] | None:
    """The branches the open Dependency Dashboard names, or None when no issue is one.

    An issue is the dashboard by its title AND an author
    `renovate_identity.is_renovate_login` admits, so a look-alike from another account holds
    no branch.
    """
    for issue in issues:
        if issue.get("title") == DASHBOARD_TITLE and is_renovate_login(
            login(issue.get("author"))
        ):
            return set(DASHBOARD_BRANCH.findall(issue.get("body") or ""))
    return None


def dashboard_holds(repo: str) -> set[str] | None:
    """The branches the Dependency Dashboard of `repo` names, or None when it gave no answer."""
    try:
        # Search by title: the dashboard is the oldest open issue, which `--limit` drops first.
        listed = gh(
            "issue", "list", "--state", "open",
            "--search", f'"{DASHBOARD_TITLE}" in:title',
            "--json", "title,body,author",
            check=False, cwd=repo,
        )  # fmt: skip
        if listed.returncode != 0:
            return None
        return dashboard_branches(json.loads(listed.stdout or "[]"))
    except OSError, subprocess.TimeoutExpired, ValueError:
        return None


def remote_branches(repo: str) -> tuple[list[Branch], str]:
    """Every branch on origin with its tip's committer time, and origin's default branch.

    Raises:
        subprocess.CalledProcessError: the fetch or the ref listing failed.
    """
    git(
        "fetch",
        "--quiet",
        "--prune",
        "origin",
        "+refs/heads/*:refs/remotes/origin/*",
        cwd=repo,
        timeout=300,
    )
    git("remote", "set-head", "origin", "--auto", cwd=repo, timeout=60)
    listed = git(
        "for-each-ref",
        "--format=%(refname:lstrip=3)%09%(committerdate:unix)%09%(symref:lstrip=3)",
        "refs/remotes/origin",
        cwd=repo,
    ).stdout
    branches, default = [], ""
    for line in listed.splitlines():
        name, when, target = line.split("\t")
        if name == "HEAD":
            default = target
        else:
            branches.append(Branch(name, int(when)))
    return branches, default


def _line(branch: Stale) -> str:
    issues = ", ".join(f"#{n}" for n in branch.issues) or "no issue in its name"
    return f"  {branch.name}  idle {branch.idle_days}d  {issues}"


def main(
    argv: list[str] | None = None,
    read_prs: Callable[[str], set[str] | None] = open_pr_heads,
    read_claims: Callable[[str], list[Claim] | None] = claims,
    read_branches: Callable[[str], tuple[list[Branch], str]] = remote_branches,
    now: Callable[[], float] = time.time,
    read_dashboard: Callable[[str], set[str] | None] = dashboard_holds,
) -> int:
    """Print the stale branches; exit 1 when there is one, 75 when a source could not be read.

    Args:
        argv: the command line, without the program name.
        read_prs: reads the open PRs' head branches; a test seam.
        read_claims: reads the findings register's open claims; a test seam.
        read_branches: reads origin's branches and default branch; a test seam.
        now: the clock; a test seam.
        read_dashboard: reads the branches the Dependency Dashboard names; a test seam.
    """
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--names",
        action="store_true",
        help="print only each stale branch's name, one per line, for a program to read",
    )
    args = parser.parse_args(argv)
    repo = primary_checkout() or str(REPO)
    heads, claimed = read_prs(repo), read_claims(repo)
    unread = [
        name
        for name, value in (("the open PRs", heads), ("the claims", claimed))
        if value is None
    ]
    if heads is None or claimed is None:
        print(f"{' and '.join(unread)} could not be read", file=sys.stderr)
        return TEMP_FAIL
    try:
        on_origin, default = read_branches(repo)
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        ValueError,
    ) as exc:
        print(f"origin's branches could not be read: {exc}", file=sys.stderr)
        return TEMP_FAIL
    dashboard = read_dashboard(repo)
    if dashboard is None:
        print(
            "the Dependency Dashboard could not be read, so no renovate/* branch is judged",
            file=sys.stderr,
        )
        on_origin = [b for b in on_origin if not b.name.startswith(RENOVATE_PREFIX)]
    held = heads | {c.worktree for c in claimed} | (dashboard or set())
    found = stale(on_origin, default, held, {c.number for c in claimed}, now())
    if args.names:
        for branch in found:
            print(branch.name)
    elif not found:
        print(f"no branch on origin idle {IDLE_DAYS}+ days that nothing holds")
    else:
        print(
            f"{len(found)} branch(es) on origin idle {IDLE_DAYS}+ days that nothing holds:"
        )
        for branch in found:
            print(_line(branch))
        print(
            "report only: open a PR for each, or delete it with `git push origin --delete <branch>`"
        )
    if dashboard is None:
        return TEMP_FAIL
    return FAILED if found else OK


if __name__ == "__main__":
    sys.exit(main())
