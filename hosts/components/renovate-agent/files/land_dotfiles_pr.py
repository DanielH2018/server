#!/usr/bin/env python3
"""Land one Renovate PR of the dotfiles repository, on checks the agent cannot influence.

The session nominates a PR and the runner starts `homelab-renovate-agent-land-dotfiles@<n>.service`,
which runs this as the operator's user. Every input is read from GitHub with the operator's token,
except an image digest's age, which Docker Hub gives. A PR is landed only when all of these hold:

- Renovate opened it, from a `renovate/` branch of the repository into `main`, and it is open.
- Its `renovate/stability-days` status is `renovate[bot]`'s and passed. An absent one refuses.
- The CI check `gate` passed on its head.
- It holds only small version bumps (`dotfiles_pins.py`) and only `renovate[bot]` pushed to its
  branch, or the operator approved its head.
- `main` has not changed one of its files since the branch was cut. Otherwise this asks Renovate
  to rebuild the branch and refuses, and a later run lands the new head. A head the operator
  approved is not rebuilt, because that voids the approval.

It then squash-merges the head it checked, through GitHub's API and pinned to that SHA. GitHub
signs the commit, and the repository's ruleset still demands the signature and the passed gate. It
does not run `bin/land`, which rebases: that would push to Renovate's branch as the operator, land
a head nobody checked, and run the PR's own git hooks. It does hold `bin/land`'s lock, because a
merge would break another session's landing halfway.

After the merge this runs `bin/land-sync`, which moves the primary
checkout's `main`, and stops. The operator's account gets the change at its next `chezmoi apply`,
and the `claude` user on both servers within 15 minutes, from `claude-dotfiles-sync`.

Usage: land_dotfiles_pr.py <pr-number>

Started as `homelab-renovate-agent-land-dotfiles@<pr-number>.service`, never by hand. Reads the environment
RENOVATE_AGENT_DOTFILES_REPO, RENOVATE_AGENT_DOTFILES_DIR (the chezmoi checkout) and
RENOVATE_AGENT_REPO_DIR (the server checkout, for its rebase script). Writes the outcome to
/var/lib/renovate-agent-land-dotfiles/<pr-number>.verdict: `REFUSED: ` for a refusal that merged
nothing, `VERDICT: settled` for a landing, and `VERDICT: unsynced` for one whose `bin/land-sync`
failed.
Exit codes: 0 landed, 3 for a refusal before any merge, 1 when the merge's outcome is unknown, 64
for an argument that is not a PR number.
"""

import fcntl
import json
import os
import signal
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.append("/usr/lib/homelab")
from agent_toolbox import REFUSED, TOOLS, UNSYNCED, AgentTools, log
from ci_verdict import CIVerdict, ci_verdict, parse_check_runs, parse_commit_statuses
from dotfiles_pins import pin_problems
from host_lib import atomic_write
from pr_checks import (
    APPROVER,
    REFUSED_EXIT,
    approved,
    pr_number,
    read_api,
    read_pr,
    read_tag_push,
    shape_problems,
    unmerged,
    why_approval,
)
from renovate_floor import SOAK_CONTEXT, pusher_problem, soak_passed
from renovate_repos import DOTFILES, LANDERS, PRRef

BASE = "main"
# The one check the ruleset on `main` requires.
GATE = "gate"
RESULTS_DIR = LANDERS[DOTFILES].verdict_dir
# `bin/land` holds the lock while CI runs on its head, for up to 30 minutes.
LOCK_WAIT_S = 2700
# `bin/land-sync` waits for a bench to end.
SYNC_TIMEOUT_S = 900
# GitHub's compare lists at most this many files, so a longer change may hide one.
COMPARE_CAP = 300


class Refusal(Exception):
    """A check failed before any merge; the message says which."""


@contextmanager
def landing_lock(checkout: str, tools: AgentTools, wait_s: float) -> Iterator[None]:
    """Hold the lock `bin/land` takes, the one landing at a time across every worktree.

    It blocks in the kernel's queue rather than polling, because `bin/land` blocks there too and a
    poll would lose to every waiting landing. No child inherits the lock: Python opens files
    close-on-exec.

    Raises:
        Refusal: the lock's directory is unreadable, or the lock was held for `wait_s`.
    """
    rc, out = tools.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=checkout
    )
    if rc != 0:
        raise Refusal(f"cannot find the lock of {checkout}")

    def give_up(_signum: int, _frame: object) -> None:
        raise Refusal(f"another landing held the lock for {wait_s / 60:.0f} minutes")

    with open(os.path.join(out.strip(), "land.lock"), "a") as lock:
        handler = signal.signal(signal.SIGALRM, give_up)
        signal.setitimer(signal.ITIMER_REAL, wait_s)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, handler)
        yield


def _unreadable(path: str) -> Refusal:
    return Refusal(f"cannot read {path.split('?')[0]} from GitHub")


def _listing(tools: AgentTools, path: str) -> list[dict]:
    """Every entry of the REST listing at `path`; raises Refusal when it cannot be read."""
    entries = read_api(tools, path)
    if entries is None:
        raise _unreadable(path)
    return entries


def _field(tools: AgentTools, path: str, key: str) -> list[dict]:
    """The list of objects under `key` at `path`; raises Refusal when it cannot be read."""
    rc, out = tools.run(["gh", "api", path])
    try:
        entries = json.loads(out)[key] if rc == 0 else None
    except json.JSONDecodeError, KeyError, TypeError:
        entries = None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise _unreadable(path)
    return entries


def gate_problem(runs: list[dict]) -> str:
    """Why the head's check runs do not show a passed gate; empty when they do."""
    verdict = ci_verdict(parse_check_runs(runs), {GATE})
    if verdict is CIVerdict.PASS:
        return ""
    state = "failed" if verdict is CIVerdict.FAIL else "has not passed"
    return f"its {GATE} check {state}"


def stale_files(moved: list[dict], files: list[dict]) -> list[str]:
    """The PR's `files` that are also in `moved`, what `BASE` changed since the branch was cut."""
    if len(moved) >= COMPARE_CAP:
        raise Refusal(f"GitHub does not list everything {BASE} changed")
    changed = {f.get(key) for f in moved for key in ("filename", "previous_filename")}
    return sorted({str(f["filename"]) for f in files if f.get("filename") in changed})


def ask_for_rebuild(number: int, checkout: str, server: str, tools: AgentTools) -> str:
    """Tick Renovate's rebase box on the PR; what to tell the reader about it.

    The script reads the repository from its working directory.
    """
    script = os.path.join(server, "scripts", "dev", "renovate_rebase.py")
    argv = ["uv", "run", "--frozen", "--project", server, "python", script, str(number)]
    rc, _ = tools.run(argv, cwd=checkout)
    if rc != 0:
        return (
            f"and renovate_rebase.py exited {rc}, so tick the PR's rebase box by hand"
        )
    return "so Renovate was asked to rebuild the branch, and a later run can land it"


def check(number: int, repo: str, checkout: str, server: str, tools: AgentTools) -> str:
    """The head SHA of PR `number` when it may land.

    Raises:
        Refusal: it may not, or GitHub's answer could not be read.
    """
    pr = read_pr(tools, repo, number)
    if pr is None:
        raise Refusal("cannot read the PR from GitHub")
    if reasons := shape_problems(pr, BASE):
        raise Refusal("; ".join(reasons))
    head = pr["headRefOid"]
    commit = f"repos/{repo}/commits/{head}"
    statuses = _listing(tools, f"{commit}/statuses?per_page=100")
    if not soak_passed(parse_commit_statuses(statuses)):
        raise Refusal(f"its head has no passed {SOAK_CONTEXT} status from Renovate")
    gate_runs = f"{commit}/check-runs?check_name={GATE}&per_page=100"
    runs = _field(tools, gate_runs, "check_runs")
    if problem := gate_problem(runs):
        raise Refusal(problem)
    files = _listing(tools, f"repos/{repo}/pulls/{number}/files?per_page=100")
    ref = f"refs/heads/{pr['headRefName']}"
    # `gh api` sends the path as it is, and a group name puts quotes and brackets in the branch.
    events = _listing(
        tools, f"repos/{repo}/activity?ref={quote(ref, safe='/')}&per_page=100"
    )
    pins = pin_problems(files, read_tag_push(tools), datetime.now(UTC))
    needs = [*pins, *filter(None, [pusher_problem(events, head)])]
    if needs:
        reviews = _listing(tools, f"repos/{repo}/pulls/{number}/reviews?per_page=100")
        if not approved(reviews, head):
            raise Refusal(f"needs {APPROVER}'s approval: {why_approval(needs)}")
    moved = _field(tools, f"repos/{repo}/compare/{head}...{BASE}", "files")
    if stale := stale_files(moved, files):
        then = (
            f"and a rebuild would void {APPROVER}'s approval"
            if needs
            else ask_for_rebuild(number, checkout, server, tools)
        )
        raise Refusal(
            f"{BASE} changed {', '.join(stale)} since the branch was cut, {then}"
        )
    return head


def merge(number: int, head: str, repo: str, tools: AgentTools) -> str | None:
    """Squash-merge `head`; the commit on `BASE`, or None when the outcome is unknown.

    Raises:
        Refusal: GitHub refused, and reports the PR unmerged.
    """
    rc, out = tools.run(
        [
            "gh", "api", "-X", "PUT", f"repos/{repo}/pulls/{number}/merge",
            "-f", "merge_method=squash", "-f", f"sha={head}",
        ]
    )  # fmt: skip
    try:
        answer = json.loads(out) if rc == 0 else None
    except json.JSONDecodeError:
        answer = None
    if isinstance(answer, dict) and answer.get("merged") is True:
        return str(answer.get("sha") or "")
    if unmerged(tools, repo, number):
        raise Refusal(f"GitHub refused the merge: {' '.join(out.split())[-200:]}")
    return None


def main(
    argv: list[str],
    tools: AgentTools = TOOLS,
    results_dir: str = RESULTS_DIR,
    lock_wait_s: float = LOCK_WAIT_S,
) -> int:
    """Check PR `argv[1]`, land it if every check passes, and record the outcome."""
    number = pr_number(argv[1]) if len(argv) == 2 else None
    if number is None:
        print(
            f"land_dotfiles_pr.py: error: {argv[1:]!r} is not a PR number",
            file=sys.stderr,
        )
        return os.EX_USAGE
    result = os.path.join(results_dir, f"{number}.verdict")
    atomic_write(result, "PENDING\n")
    repo = os.environ.get("RENOVATE_AGENT_DOTFILES_REPO", "DanielH2018/dotfiles")
    checkout = os.environ.get(
        "RENOVATE_AGENT_DOTFILES_DIR", "/home/ubuntu/.local/share/chezmoi"
    )
    server = os.environ.get("RENOVATE_AGENT_REPO_DIR", "/home/ubuntu/server")
    ref = PRRef(DOTFILES, number)
    try:
        with landing_lock(checkout, tools, lock_wait_s):
            head = check(number, repo, checkout, server, tools)
            log(f"{ref} passed every check; merging {head[:8]}")
            landed = merge(number, head, repo, tools)
    except Refusal as exc:
        log(f"{ref} refused: {exc}")
        atomic_write(result, f"{REFUSED}{exc}\n")
        return REFUSED_EXIT
    if landed is None:
        atomic_write(result, f"VERDICT: none (GitHub does not say if {ref} merged)\n")
        return 1
    rc, out = tools.run(
        [os.path.join(checkout, "bin", "land-sync")],
        cwd=checkout,
        timeout=SYNC_TIMEOUT_S,
    )
    print(out, flush=True)
    if rc == 0:
        line = f"VERDICT: settled ({ref} landed as {landed[:8]})"
    else:
        line = (
            f"{UNSYNCED}({ref} landed as {landed[:8]}, but bin/land-sync exited {rc}; "
            "run it before any chezmoi apply)"
        )
    log(line)
    atomic_write(result, line + "\n")
    return 0


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    sys.exit(main(sys.argv))
