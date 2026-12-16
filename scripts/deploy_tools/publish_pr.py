#!/usr/bin/env python3
"""Publish a cron's local commit as a pull request, and start the landing that merges it.

The unattended crons that commit -- docs-refresh and eval-run -- each
carried this sequence inline, byte for byte, in a template. A repository ruleset rejects every direct write to master, so the only way a cron
lands anything is: put the commit on a fresh branch, push that, take the commit back off
the local master so ``homelab-checkout-sync`` can still fast-forward it once the squash lands
under a new SHA, open the PR, and hand it to a detached ``land.py`` that merges it.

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
made it, because what to stage and how to word it is the cron's business. It prints ONE
line to stdout that the caller can alert with, and its exit code says what state the
tree is in:

  0  branch pushed, PR opened; the local commit is gone. Its landing started, or every
     landing slot was busy and the next run's ``unlanded`` merges the PR once it is green
  1  the branch never reached origin -- the commit is still local on HEAD. Nothing to
     clean up on origin; the caller's next ``prepare_tree`` discards it
  2  the branch IS on origin but the PR could not be opened or its landing could not be
     started -- and the local commit is already gone. The caller's next run sees the
     branch through ``unlanded`` and refuses. Also covers the
     rarer case where ``reset --hard HEAD~1`` itself failed after the push: the branch is
     on origin, but the local commit is NOT gone -- master is still one commit ahead of
     origin, named as such in the message, and the run stops before attempting a PR

``open-pr`` prints the number of the first open PR whose head starts with the prefix, or
nothing. A ``gh`` failure prints nothing, exactly as the inline ``|| true`` did: the guard
is "do not stack on an open PR", and an unreachable GitHub is reported by the publish step
that follows, not here. A ``gh`` TIMEOUT is the one exception and prints ``unknown``, which
is non-empty so a caller gating on ``[ -n "$OPEN_PR" ]`` refuses rather than publishing a
second branch -- see ``OPEN_PR_UNKNOWN``. That sentinel is load-bearing inside ``unlanded``,
which is what the three crons call; the subcommand stays because the lookup on its own is
the useful thing to run by hand.

``unlanded`` answers "is there work from a previous run that never landed", which is the
guard the three crons need BEFORE they regenerate and commit. It reads origin rather than
the open-PR list because ``gh pr create`` runs after the push: a create failure leaves
``<prefix><stamp>`` on origin with no PR and no local trace at all, and an open-PR check
passes cleanly in exactly that state. Merged branches are deleted on this repo
(``deleteBranchOnMerge``), so a surviving head always means unlanded work. Its exit codes:

  0  nothing unlanded; it prints nothing
  1  origin could not be read -- fail closed, because ``|| true`` on an unreachable origin
     reads as "no stale branch" and publishes straight into the state this refuses
  2  a branch is on origin and its PR is open -- benign, its landing is waiting on CI. A PR
     whose checks are already green is merged here, the backstop for a landing that died or never started (see ``merge_if_stalled``)
  3  a branch is on origin with NO open PR -- the state a create failure leaves behind, and
     the one a human has to clear
  4  a branch is on origin and its PR is open with a FAILED check. Its landing has stopped
     at ``pr-ci-red`` and nothing retries it, so the PR blocks every later run until a human
     fixes or closes it. A PR that CONFLICTS with its base is the same code, with its own
     message: GitHub creates no ``pull_request`` run for it, so CI never starts and its
     landing has nothing to wait on. Under ``--regenerable`` a conflicting PR is closed and
     its branch deleted instead, and the exit is 0 with a line saying so; a failed close
     stays 4.

Run: uv run pytest scripts/deploy_tools/tests/release/test_publish_pr.py
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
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
    UNLANDED_NO_PR,
    UNLANDED_NOTHING,
    UNLANDED_ORIGIN_UNREADABLE,
    UNLANDED_PR_OPEN,
    UNLANDED_PR_RED,
)
from lib import detach_fork
from lib import gh as gh_mod
from lib import git as git_mod

from lib import host_modules
from ci_verdict import (
    CI_GATE_NAME,
    CI_GATE_NEEDS_JOBS,
    CheckRun,
    RunState,
    parse_rollup,
)
from deploy_tools.land_lib.pr_json import parse_view
from lib.json_types import as_object

FAILURE_TAIL = 400

# Non-empty on purpose: an empty answer reads as "no PR" and would let a run publish a second branch
# on an answer GitHub never gave.
OPEN_PR_UNKNOWN = "unknown"

# `lib.git.git` has no default timeout and git has no connect timeout, so a blackholed origin would
# hang the cron until TimeoutStartSec.
LS_REMOTE_TIMEOUT_S = 30.0

# Run with this interpreter, not through `land.sh`: that wrapper execs `uv` from PATH, which
# docs-refresh's cron PATH lacks.
LAND_SCRIPT = Path(__file__).resolve().parent / "land.py"

# `land.py --detach` resolves `--since`, forks and returns; it does not wait for anything.
LAND_START_TIMEOUT_S = 60.0

# `gh pr create` prints the new PR's URL as its last line.
PR_URL = re.compile(r"/pull/(\d+)\s*$")

# GitHub computes `mergeable` lazily after the base moves, so a first read can answer UNKNOWN.
MERGEABLE_SETTLED = frozenset({"MERGEABLE", "CONFLICTING"})
MERGEABLE_REREADS = 3
MERGEABLE_REREAD_S = 5.0

# The shell's convention for a command killed on timeout; callers must not meet it as a traceback.
GH_TIMEOUT_RC = 124

Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class PublishTools:
    """The process boundaries, injectable so a test drives the sequence without a remote."""

    git: Runner
    gh: Runner
    land: Runner
    sleep: Callable[[float], None] = time.sleep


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

    Both ``gh`` calls in ``publish`` sit AFTER the push and after ``reset --hard HEAD~1``, so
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


def run_gh(tools: PublishTools, *args: str) -> subprocess.CompletedProcess[str]:
    return run_bounded(tools.gh, "gh", *args)


def pr_number(create_output: str) -> str:
    """The PR number from ``gh pr create``'s output, or ``""`` when it printed no PR URL."""
    lines = (create_output or "").strip().splitlines()
    match = PR_URL.search(lines[-1]) if lines else None
    return match.group(1) if match else ""


def branch_name(prefix: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%d-%H%M")
    return f"{prefix}{stamp}"


def publish(
    prefix: str,
    title: str,
    body: str,
    tools: PublishTools,
    now: datetime | None = None,
) -> PublishOutcome:
    """Move HEAD's commit onto ``<prefix><stamp>``, push it, open a PR and start its landing."""
    branch = branch_name(prefix, now)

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
        # Report rc 2 (branch published, human must clear it) rather than open a PR while master
        # disagrees with origin.
        return PublishOutcome(
            PUBLISH_PUSHED_NO_PR,
            f"{branch} pushed but resetting local master to drop its commit failed; "
            f"master is still one commit ahead of origin until this is cleared by hand: "
            f"{failure_tail(proc)}",
            branch,
        )
    tools.git("branch", "-D", branch)

    proc = run_gh(
        tools, "pr", "create", "--head", branch, "--title", title, "--body", body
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

    # A REST merge does not delete the branch; the repo's deleteBranchOnMerge does, and `unlanded`
    # relies on that.
    proc = run_bounded(
        tools.land,
        "land.py",
        "--pr",
        number,
        "--arm-merge",
        "--await-merge",
        "--detach",
    )
    # Busy slots leave the tree as published: `merge_if_stalled` in the next `unlanded` lands it.
    if proc.returncode == LAND_GAVE_UP:
        return PublishOutcome(
            PUBLISH_PUBLISHED,
            f"PR #{number} opened for {branch}; no landing started because every landing "
            f"slot was busy, so the next run merges it once its checks are green",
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


@dataclass(frozen=True)
class PrView:
    """A PR as ``gh pr view`` reported it; ``UNREAD`` stands for a read that failed.

    Attributes:
      head: the head commit's SHA, ``""`` when unread.
      mergeable: GitHub's ``mergeable`` answer, ``"unread"`` when the view holds none.
      review_decision: GitHub's ``reviewDecision``, ``""`` when there is none.
      checks: the status rollup, parsed.
    """

    head: str = ""
    mergeable: str = "unread"
    review_decision: str = ""
    checks: tuple[CheckRun, ...] = ()


# Reads as "checks pending" to every reader: no merge, and no red report on the strength of an
# answer GitHub never gave.
UNREAD = PrView()


def pr_view(number: str, tools: PublishTools) -> PrView:
    """The PR's head, mergeability, review decision and check rollup.

    Returns:
      The parsed view, or ``UNREAD`` when ``gh`` failed or answered something that does not
      parse as a view.
    """
    proc = run_gh(
        tools,
        "pr",
        "view",
        number,
        "--json",
        "headRefOid,mergeable,reviewDecision,statusCheckRollup",
    )
    if proc.returncode != 0:
        return UNREAD
    try:
        obj = as_object(json.loads(proc.stdout or "{}"), "gh pr view")
        checks = parse_rollup(obj.pop("statusCheckRollup", None))
        fields = parse_view(obj)
    except ValueError:
        return UNREAD
    return PrView(
        head=fields.get("headRefOid", ""),
        mergeable=fields.get("mergeable") or "unread",
        review_decision=fields.get("reviewDecision", ""),
        checks=tuple(checks),
    )


def settled_view(number: str, view: PrView, tools: PublishTools) -> PrView:
    """``view``, re-read until GitHub has decided whether the PR conflicts with its base.

    Re-reads at most ``MERGEABLE_REREADS`` times, ``MERGEABLE_REREAD_S`` apart, while
    ``mergeable`` is neither MERGEABLE nor CONFLICTING; a failed read counts as undecided.

    Returns:
      The last view read, which is still undecided when every re-read was.
    """
    for _ in range(MERGEABLE_REREADS):
        if view.mergeable in MERGEABLE_SETTLED:
            break
        tools.sleep(MERGEABLE_REREAD_S)
        view = pr_view(number, tools)
    return view


def failed_checks(view: PrView) -> list[str]:
    """The names of the checks in ``view`` that concluded red, in rollup order.

    The gate job is ``if: always()``, so a cancelled run still runs it and it concludes
    ``FAILURE`` on a head no job failed on. ``hosts/lib/ci_verdict.py`` excuses that
    gate once the check-suites API confirms the suite was cancelled. The rollup carries no
    suite, so this excuses a failed gate whenever a need was cancelled and no need failed. A
    need past its ``timeout-minutes`` also reads cancelled and is excused with it: that errs
    toward "no verdict", the same side CANCELLED itself takes. A conclusion
    ``CheckRun.state`` grades FAIL, such as ``ACTION_REQUIRED``, counts as red.
    """
    needs = [c for c in view.checks if c.name in CI_GATE_NEEDS_JOBS]
    cancelled_run = any(c.conclusion == "cancelled" for c in needs) and not any(
        c.state is RunState.FAIL for c in needs
    )
    return [
        c.name or "?"
        for c in view.checks
        if c.state is RunState.FAIL and not (cancelled_run and c.name == CI_GATE_NAME)
    ]


def merge_if_stalled(number: str, view: PrView, tools: PublishTools) -> str:
    """Merge an open PR whose checks are green, at the head those checks ran on.

    The backstop for a landing that died or never started. ``publish`` starts one per PR, so in
    the normal case this finds checks still running and does nothing. A PR whose checks are
    green but whose landing is gone would otherwise stay open, and every later run of
    its cron would skip on it. The merge is the same REST call ``land_lib/merge.py`` makes,
    pinned with ``sha`` so GitHub refuses it if the head moved after the checks were read.

    Args:
      number: the PR number.
      view: the PR as ``pr_view`` read it.
      tools: the process boundaries.

    Returns:
      ``""`` when the PR is not stalled: checks pending or failing, changes requested, or a
      lookup that failed. Otherwise a clause for the caller's message saying the PR was merged
      or why the merge was refused.
    """
    # Green needs the CI gate itself: a rollup holding only an app's check, such as GitGuardian's,
    # is a PR whose CI never ran.
    green = any(c.name == CI_GATE_NAME for c in view.checks) and all(
        c.passed for c in view.checks
    )
    # A requested change is a human asking for this PR not to merge as it stands.
    if view.review_decision == "CHANGES_REQUESTED" or not green or not view.head:
        return ""
    proc = run_gh(
        tools,
        "api",
        "-X",
        "PUT",
        f"repos/{{owner}}/{{repo}}/pulls/{number}/merge",
        "-f",
        "merge_method=squash",
        "-f",
        f"sha={view.head}",
    )
    if proc.returncode != 0:
        return f"its checks are green but the merge was refused: {failure_tail(proc)}"
    return f"its checks were green and no landing had merged it, so it was merged at {view.head[:8]}"


def open_pr(prefix: str, tools: PublishTools, branch: str = "") -> str:
    """The number of the first open PR whose head branch starts with ``prefix``, else ``""``.

    Args:
      prefix: the branch prefix to match a head against.
      tools: the process boundaries.
      branch: when given, require this EXACT head instead of the prefix. ``unlanded`` needs
        that: several heads can sit under one prefix, and a PR open on a different one would
        otherwise clear an orphan and name the wrong branch in the message.

    Returns:
      The PR number as a string, ``""`` when nothing matched, or ``OPEN_PR_UNKNOWN`` when the
      lookup timed out. The anonymous GitHub quota is 60/hour and shared per host, so a slow
      ``pr list`` is reachable in normal operation, and every caller reads an empty answer as
      "no PR is open, publish another branch".
    """
    try:
        proc = tools.gh("pr", "list", "--state", "open", "--json", "number,headRefName")
    except subprocess.TimeoutExpired:
        return OPEN_PR_UNKNOWN
    if proc.returncode != 0:
        return ""
    try:
        prs = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return ""
    for pr in prs:
        head = str(pr.get("headRefName", ""))
        matched = head == branch if branch else head.startswith(prefix)
        if matched:
            return str(pr["number"])
    return ""


def discard_conflicting(
    number: str, branch: str, tools: PublishTools
) -> PublishOutcome:
    """Close a regenerable PR that conflicts with its base, and delete its branch.

    Deleting the branch is what clears the gate: ``unlanded`` reads origin's heads, so a PR
    closed with its branch left behind reads as exit 3 on the next run.
    """
    proc = run_gh(
        tools,
        "pr",
        "close",
        number,
        "--delete-branch",
        "--comment",
        "Conflicts with master. Everything here is generated, so the next run regenerates "
        "it from master instead.",
    )
    if proc.returncode != 0:
        return PublishOutcome(
            UNLANDED_PR_RED,
            f"PR #{number} from a previous run conflicts with its base on {branch}, and "
            f"closing it failed: {failure_tail(proc)}",
            branch,
        )
    return PublishOutcome(
        UNLANDED_NOTHING,
        f"closed PR #{number} and deleted {branch}: it conflicted with its base, and this "
        f"run regenerates its content from master",
        branch,
    )


def unlanded(
    prefix: str, tools: PublishTools, regenerable: bool = False
) -> PublishOutcome:
    """Whether a previous run's branch is still on origin, and whether it has an open PR.

    ``git ls-remote`` decides; the PR number only labels the finding. That order is
    deliberate twice over. ``ls-remote`` authenticates over git's own credential path rather
    than through ``gh``, so the common (clean) case spends nothing from the shared 60/hour
    GitHub quota that makes ``gh`` time out in the first place. And the ABSENCE of a PR is
    the interesting case, so a PR lookup that fails must not be able to clear the branch.

    Args:
      prefix: the branch prefix the caller publishes under.
      tools: the process boundaries.
      regenerable: the branch holds only output the caller's next run rebuilds from master.
        A PR of that kind that conflicts with its base is closed and its branch deleted, and
        the run goes on, since a person resolving the conflict would only redo the generator.
    """
    try:
        proc = tools.git(
            "ls-remote",
            "--heads",
            "origin",
            f"{prefix}*",
            timeout=LS_REMOTE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return PublishOutcome(
            UNLANDED_ORIGIN_UNREADABLE,
            f"origin did not answer within {LS_REMOTE_TIMEOUT_S:.0f}s when checking for an "
            f"unlanded {prefix}* branch",
            "",
        )
    if proc.returncode != 0:
        return PublishOutcome(
            UNLANDED_ORIGIN_UNREADABLE,
            f"cannot reach origin to check for an unlanded {prefix}* branch: {failure_tail(proc)}",
            "",
        )
    heads = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    if not heads:
        return PublishOutcome(UNLANDED_NOTHING, "", "")

    branch = heads[0].split("refs/heads/", 1)[-1].strip()
    number = open_pr(prefix, tools, branch=branch)
    if number == OPEN_PR_UNKNOWN:
        return PublishOutcome(
            UNLANDED_NO_PR,
            f"branch {branch} is on origin and the open-PR lookup did not answer; treating "
            f"it as unpublished. Check it and open the PR by hand if it has none",
            branch,
        )
    if number:
        view = settled_view(number, pr_view(number, tools), tools)
        red = failed_checks(view)
        if red:
            return PublishOutcome(
                UNLANDED_PR_RED,
                f"PR #{number} from a previous run is open with failed checks "
                f"({', '.join(red)}) on {branch}; its landing has stopped and every later "
                f"run skips until it is fixed or closed",
                branch,
            )
        if view.mergeable == "CONFLICTING":
            if regenerable:
                return discard_conflicting(number, branch, tools)
            return PublishOutcome(
                UNLANDED_PR_RED,
                f"PR #{number} from a previous run conflicts with its base on {branch}; "
                f"GitHub runs no CI on a conflicting PR, so it never lands and every later "
                f"run skips until the base is merged into it or it is closed",
                branch,
            )
        # Still UNLANDED_PR_OPEN after a merge: this run's tree predates the merge, so the next run
        # starts from a master that holds it.
        merged = merge_if_stalled(number, view, tools)
        return PublishOutcome(
            UNLANDED_PR_OPEN,
            f"PR #{number} from a previous run is still open ({branch}, "
            f"mergeable={view.mergeable})" + (f"; {merged}" if merged else ""),
            branch,
        )
    return PublishOutcome(
        UNLANDED_NO_PR,
        f"branch {branch} is on origin with NO open PR — a previous run published it but "
        f"never opened one, and the local tree cannot show this. Open the PR by hand",
        branch,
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
    body = pub.add_mutually_exclusive_group(required=True)
    body.add_argument("--body")
    body.add_argument("--body-file", type=Path)

    opn = sub.add_parser(
        "open-pr", help="print the number of an open PR under the prefix"
    )
    opn.add_argument("--prefix", required=True)

    unl = sub.add_parser(
        "unlanded", help="report a previous run's branch still sitting on origin"
    )
    unl.add_argument("--prefix", required=True)
    unl.add_argument(
        "--regenerable",
        action="store_true",
        help="the branch holds only output the next run regenerates: close a PR that "
        "conflicts with its base and delete its branch, instead of exiting 4",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    tools = real_tools(args.repo, getattr(args, "land_script", LAND_SCRIPT))
    if args.command == "open-pr":
        print(open_pr(args.prefix, tools), end="")
        return 0
    if args.command == "unlanded":
        outcome = unlanded(args.prefix, tools, args.regenerable)
    else:
        body = args.body if args.body is not None else args.body_file.read_text()
        outcome = publish(args.prefix, args.title, body, tools)
    # The cron callers capture both streams with 2>&1; a reader of stdout alone gets only a
    # success's line.
    if outcome.message:
        print(outcome.message, file=sys.stdout if outcome.rc == 0 else sys.stderr)
    return outcome.rc


if __name__ == "__main__":
    sys.exit(main())
