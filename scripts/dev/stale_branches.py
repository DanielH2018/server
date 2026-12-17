#!/usr/bin/env python3
"""Report the branches on origin that no open PR and no claim holds, idle for a week or more.

`delete_branch_on_merge` deletes a branch only when its PR merges, and the worktree sweep never
deletes a remote branch. A branch pushed without a PR, or the head of a PR closed unmerged,
therefore stays on GitHub until someone notices it. This report names each such branch, its
idle days, and the issues its fan-out batch name carries, so a person or a batch can choose
between a PR and a delete. It deletes nothing.

A branch is held, and never reported, when an open PR has it as its head, when a claim in the
findings register names it, or when a claim covers an issue its batch name carries. A fan-out
batch's issues are claimed under the orchestrator's branch, not the batch's own, so only the
issue number joins a batch branch to its claim. `held_branches.py` owns both readers. A register that cannot be
read fails the report, because an unread register would report every branch it holds.
`renovate/*` branches are out of scope: `renovate_branch_sweep.py` reports those. The default
branch is never reported.

A branch's idle time is the age of its tip commit's committer date, read from the
remote-tracking refs after one `git fetch --prune origin`. The default branch is origin's
`HEAD`, which `git remote set-head origin --auto` reads first, because a CI checkout has none.

`.github/workflows/stale-branches.yml` runs the report weekly. Its non-zero exit fails that
run, and `scheduled_report.py` keeps one issue listing the branches open until a run finds none.

Usage:
    uv run python scripts/dev/stale_branches.py
    uv run python scripts/dev/stale_branches.py --names   # one branch name per line

Exit codes: 0 no stale branch; 1 the report names at least one stale branch; 75 the open
PRs, the claims or origin's branches could not be read, so nothing was judged.
"""

import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from lib.fanout_branch import batch_issues
from dev.held_branches import Claim, claims, open_pr_heads
from dev.renovate_branch_sweep import BRANCH_PREFIX as RENOVATE_PREFIX
from lib.cli_help import ArgumentParser
from lib.exit_codes import (
    FAILED,
    OK,
    TEMP_FAIL,
)
from lib.git import git
from lib.repo_paths import REPO
from lib.worktrees import primary_checkout

IDLE_DAYS = 7
_DAY_S = 86400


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
        and not b.name.startswith(RENOVATE_PREFIX)
        and b.name not in held
        and not claimed_issues.intersection(batch_issues(b.name))
        and now - b.tip_time >= IDLE_DAYS * _DAY_S
    ]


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
) -> int:
    """Print the stale branches; exit 1 when there is one, 75 when a source could not be read.

    Args:
        argv: the command line, without the program name.
        read_prs: reads the open PRs' head branches; a test seam.
        read_claims: reads the findings register's open claims; a test seam.
        read_branches: reads origin's branches and default branch; a test seam.
        now: the clock; a test seam.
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
    held = heads | {c.worktree for c in claimed}
    found = stale(on_origin, default, held, {c.number for c in claimed}, now())
    if args.names:
        for branch in found:
            print(branch.name)
        return FAILED if found else OK
    if not found:
        print(
            f"no branch on origin idle {IDLE_DAYS}+ days without an open PR or a claim"
        )
        return OK
    print(
        f"{len(found)} branch(es) on origin idle {IDLE_DAYS}+ days with no open PR and no claim:"
    )
    for branch in found:
        print(_line(branch))
    print(
        "report only: open a PR for each, or delete it with `git push origin --delete <branch>`"
    )
    return FAILED


if __name__ == "__main__":
    sys.exit(main())
