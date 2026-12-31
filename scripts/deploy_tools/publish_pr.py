#!/usr/bin/env python3
"""Publish a cron's local commit as a pull request, and start the landing that merges it.

docs-refresh, the unattended cron that commits, calls it. A repository ruleset rejects every
direct write to master, so the only way a cron lands anything is: put the commit on a fresh
branch, push that, take the commit back off the local master so ``homelab-checkout-sync`` can
still fast-forward it once the squash lands under a new SHA, open the PR, and hand it to a
detached ``land.py`` that merges it.

WHY A LANDING AND NOT GITHUB'S AUTO-MERGE. When this was written, a ruleset blocked every
auto-merged PR, because auto-merge never applies a bypass. Ruleset 27167149
blocks it again, and the landing also merges at the head SHA it read green and then deploys
the merge. ``land.py --arm-merge --await-merge`` waits for CI and merges through
the REST endpoint, pinned to that SHA. ``--detach`` matters as much as the merge. The callers read this script's output
through a pipe, so a landing that inherited it would hold the caller's run open for the whole
CI wait. The detached landing closes every inherited descriptor
from 3 up and rebinds its stdio to its own log (``land_lib/detach.py``). The callers are
system units, and a system unit kills its whole cgroup when its script exits, so the landing
starts in the operator's user manager instead (``lib/detach_fork.py:in_user_manager``).

``publish`` expects the commit to already be at HEAD of the caller's own worktree; the caller
made it, because what to stage and how to word it is the cron's business. It first deletes
every branch under the prefix on origin, which closes the PR of an earlier run: that content is
generated, so it is made again rather than judged. The caller must therefore publish only output
its next run rebuilds from master. It prints ONE line to stdout that the caller can alert with,
and names a branch it deletes on stderr. Its exit code says what state the tree is in:

  0  branch pushed, PR opened; the local commit is gone. Its landing started, or every
     landing slot was busy and the next run's publish replaces the PR
  1  the branch never reached origin, or an earlier run's branch could not be deleted -- the
     commit is still local on HEAD. Nothing new is on origin; the caller's next
     ``prepare_tree`` discards it
  2  the branch IS on origin but the PR could not be opened or its landing could not be
     started -- and the local commit is already gone. The caller's next publish deletes the
     branch. Also covers the rarer case where ``reset --hard HEAD~1`` itself failed after the
     push: the branch is on origin, but the local commit is NOT gone -- master is still one
     commit ahead of origin, named as such in the message, and the run stops before attempting
     a PR

Run: uv run pytest scripts/deploy_tools/tests/release/test_publish_pr.py
"""

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable


from lib.cli_help import ArgumentParser

from lib.exit_codes import (
    LAND_GAVE_UP,
    PUBLISH_PUBLISHED,
    PUBLISH_PUSHED_NO_PR,
    PUBLISH_STILL_LOCAL,
)
from lib import detach_fork
from lib import gh as gh_mod
from lib import git as git_mod

FAILURE_TAIL = 400

# `lib.git.git` has no default timeout and git has no connect timeout, so a blackholed origin would
# hang the cron until TimeoutStartSec.
ORIGIN_TIMEOUT_S = 30.0

# Run with this interpreter, not through `land.sh`: that wrapper execs `uv` from PATH, which
# docs-refresh's cron PATH lacks.
LAND_SCRIPT = Path(__file__).resolve().parent / "land.py"

# `land.py --detach` resolves `--since`, forks and returns; it does not wait for anything.
LAND_START_TIMEOUT_S = 60.0

# `gh pr create` prints the new PR's URL as its last line.
PR_URL = re.compile(r"/pull/(\d+)\s*$")

# The shell's convention for a command killed on timeout; callers must not meet it as a traceback.
GH_TIMEOUT_RC = 124

Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class PublishTools:
    """The process boundaries, injectable so a test drives the sequence without a remote."""

    git: Runner
    gh: Runner
    land: Runner


def real_tools(
    repo: Path,
    land_script: Path = LAND_SCRIPT,
    read_cgroup: Callable[[], str] | None = None,
    run_process: Runner = subprocess.run,
) -> PublishTools:
    def git(
        *args: str, timeout: float | None = None
    ) -> subprocess.CompletedProcess[str]:
        return git_mod.git(*args, cwd=repo, check=False, timeout=timeout)

    def gh(*args: str) -> subprocess.CompletedProcess[str]:
        return gh_mod.gh(*args, check=False)

    def land(*args: str) -> subprocess.CompletedProcess[str]:
        # The landing needs `uv` and kubectl on PATH; cron provides neither directory.
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join(
            [
                str(Path.home() / ".local/bin"),
                "/usr/local/bin",
                env.get("PATH", "/usr/bin:/bin"),
            ]
        )
        # A cron's system unit would kill the detached landing when the cron exits.
        argv, env = detach_fork.in_user_manager(
            [sys.executable, str(land_script), *args], repo, env, read_cgroup
        )
        return run_process(
            argv,
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=LAND_START_TIMEOUT_S,
        )

    return PublishTools(git=git, gh=gh, land=land)


@dataclass(frozen=True)
class PublishOutcome:
    rc: int
    message: str
    branch: str


def failure_tail(proc: subprocess.CompletedProcess[str]) -> str:
    """The last ``FAILURE_TAIL`` characters of a failed command's output, on one line."""
    text = " ".join((proc.stdout or "").split() + (proc.stderr or "").split())
    return text[-FAILURE_TAIL:]


def run_bounded(
    tool: Runner, name: str, *args: str
) -> subprocess.CompletedProcess[str]:
    """``tool(*args)`` with a timeout reported as a failed process rather than a raise.

    ``gh pr create`` and the landing sit AFTER the push and after ``reset --hard HEAD~1``, so
    the true state at a timeout is branch-on-origin / commit-gone / no-PR -- exit 2. A raise
    propagates out of ``main`` as exit 1 with a traceback, which is the code that promises the
    commit is still local and there is nothing to clean up on origin.
    """
    try:
        return tool(*args)
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            args=[name, *args],
            returncode=GH_TIMEOUT_RC,
            stdout="",
            stderr=f"{name} {' '.join(args[:2])} timed out after {exc.timeout}s",
        )


def pr_number(create_output: str) -> str:
    """The PR number from ``gh pr create``'s output, or ``""`` when it printed no PR URL."""
    lines = (create_output or "").strip().splitlines()
    match = PR_URL.search(lines[-1]) if lines else None
    return match.group(1) if match else ""


def branch_name(prefix: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%d-%H%M")
    return f"{prefix}{stamp}"


def drop_older(prefix: str, tools: PublishTools) -> str:
    """Delete every branch under ``prefix`` on origin, which closes its open PR.

    Returns:
      ``""`` when origin holds none of them afterwards, else why that is not so.
    """
    try:
        proc = tools.git(
            "ls-remote",
            "--heads",
            "origin",
            f"{prefix}*",
            timeout=ORIGIN_TIMEOUT_S,
        )
        if proc.returncode != 0:
            return f"cannot list the older {prefix}* branches: {failure_tail(proc)}"
        heads = [
            line.split("refs/heads/", 1)[-1].strip()
            for line in (proc.stdout or "").splitlines()
        ]
        # ls-remote matches the tail of a ref, so it also lists `other/<prefix>x`.
        older = [head for head in heads if head.startswith(prefix)]
        if not older:
            return ""
        print(f"deleting {', '.join(older)} from origin", file=sys.stderr)
        proc = tools.git("push", "origin", "--delete", *older, timeout=ORIGIN_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        return f"origin did not answer within {exc.timeout:.0f}s"
    if proc.returncode != 0:
        return f"cannot delete {', '.join(older)}: {failure_tail(proc)}"
    return ""


def publish(
    prefix: str,
    title: str,
    body: str,
    tools: PublishTools,
    now: datetime | None = None,
) -> PublishOutcome:
    """Move HEAD's commit onto ``<prefix><stamp>``, push it, open a PR and start its landing."""
    branch = branch_name(prefix, now)

    blocked = drop_older(prefix, tools)
    if blocked:
        return PublishOutcome(
            PUBLISH_STILL_LOCAL,
            f"an earlier save could not be cleared, so nothing was published: {blocked}",
            branch,
        )

    proc = tools.git("branch", branch, "HEAD")
    if proc.returncode != 0:
        return PublishOutcome(
            PUBLISH_STILL_LOCAL,
            f"could not create {branch}; commit is local on master: {failure_tail(proc)}",
            branch,
        )

    proc = tools.git("push", "-u", "origin", branch)
    if proc.returncode != 0:
        # The branch never reached origin, so it is a dead local ref pointing at the same
        # commit as master. Left behind, a retry inside the same UTC minute fails at
        # `git branch` with "already exists" and reports the wrong cause. Best-effort: the
        # push already failed, so there is nothing more informative to do if this fails too.
        tools.git("branch", "-D", branch)
        return PublishOutcome(
            PUBLISH_STILL_LOCAL,
            f"publishing {branch} failed; commit is local on master: {failure_tail(proc)}",
            branch,
        )

    # Take the commit off local master BEFORE opening the PR: after the squash lands under a new
    # SHA, a master one commit ahead is no ancestor of origin/master and checkout-sync refuses it.
    # HEAD~1, not origin/master: callers do not fetch, so resetting to it could move master
    # backwards.
    proc = tools.git("reset", "--hard", "HEAD~1")
    if proc.returncode != 0:
        # Report rc 2 (branch published) rather than open a PR while master disagrees with
        # origin.
        return PublishOutcome(
            PUBLISH_PUSHED_NO_PR,
            f"{branch} pushed but resetting local master to drop its commit failed; "
            f"master is still one commit ahead of origin until this is cleared by hand: "
            f"{failure_tail(proc)}",
            branch,
        )
    tools.git("branch", "-D", branch)

    proc = run_bounded(
        tools.gh,
        "gh",
        "pr",
        "create",
        "--head",
        branch,
        "--title",
        title,
        "--body",
        body,
    )
    if proc.returncode != 0:
        return PublishOutcome(
            PUBLISH_PUSHED_NO_PR,
            f"{branch} published but PR creation failed: {failure_tail(proc)}",
            branch,
        )

    number = pr_number(proc.stdout)
    if not number:
        return PublishOutcome(
            PUBLISH_PUSHED_NO_PR,
            f"PR opened for {branch} but gh printed no PR number, so no landing was started: "
            f"{failure_tail(proc)}",
            branch,
        )

    proc = run_bounded(
        tools.land,
        "land.py",
        "--pr",
        number,
        "--arm-merge",
        "--await-merge",
        "--detach",
    )
    if proc.returncode == LAND_GAVE_UP:
        return PublishOutcome(
            PUBLISH_PUBLISHED,
            f"PR #{number} opened for {branch}; no landing started because every landing "
            f"slot was busy, so the next run replaces it",
            branch,
        )
    if proc.returncode != 0:
        return PublishOutcome(
            PUBLISH_PUSHED_NO_PR,
            f"PR #{number} opened for {branch} but its landing could not be started: "
            f"{failure_tail(proc)}",
            branch,
        )

    return PublishOutcome(
        PUBLISH_PUBLISHED, f"PR opened for {branch}; landing PR #{number}", branch
    )


def build_parser() -> argparse.ArgumentParser:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="the checkout holding the commit at HEAD (default: cwd)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    pub = sub.add_parser(
        "publish", help="push HEAD's commit as a branch and open the PR"
    )
    pub.add_argument(
        "--prefix", required=True, help='branch prefix, e.g. "docs-refresh/"'
    )
    pub.add_argument("--title", required=True)
    pub.add_argument(
        "--land-script",
        type=Path,
        default=LAND_SCRIPT,
        help="the landing entry point, run with this interpreter (default: the sibling land.py)",
    )
    pub.add_argument("--body", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    tools = real_tools(args.repo, args.land_script)
    outcome = publish(args.prefix, args.title, args.body, tools)
    # The cron captures both streams with 2>&1; a reader of stdout alone gets only a success's
    # line.
    print(outcome.message, file=sys.stdout if outcome.rc == 0 else sys.stderr)
    return outcome.rc


if __name__ == "__main__":
    sys.exit(main())
