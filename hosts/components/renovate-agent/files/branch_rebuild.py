"""Ask Renovate to rebuild a PR's branch on master, and wait for a rebuilt head that may land.

`refresh` ticks Renovate's rebase box and returns. `rebuild` ticks it for a PR whose head a
landing refused as stale, then waits for Renovate to push a new head and for that head's CI.

Renovate looks its versions up again when it rebuilds. A new head whose changed lines are not
exactly the refused head's is a different update, which no session has assessed, so it is not tried.

The box, and never GitHub's update-branch call. An update pushes a merge commit under the
caller's own account: the lander's pusher check then asks for the operator's approval, the new
head carries no `renovate/stability-days` status, and Renovate stops updating a branch somebody
else pushed to. A rebuild is Renovate's own push.

Every read here is one GitHub documents as open to any token on a public repository, or one the
runner's token has the permission for. It has none for commit statuses.

Nothing here decides that a PR may land. The runner starts the lander again on the rebuilt head,
and the lander runs every one of its checks there. Stdlib only, like the rest of the agent.
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import NamedTuple
from urllib.parse import quote

from agent_toolbox import AgentTools
from ci_verdict import (
    CI_GATE_NAME,
    CIVerdict,
    CommitStatus,
    ci_verdict,
    parse_check_runs,
    parse_commit_statuses,
)
from renovate_floor import SOAK_CONTEXT, changed_lines, soak_kept

# Covers Renovate's push and the new head's CI, so a tick Renovate ignores cannot hold the run's
# other nominations until its deadline.
WAIT_S = 3600
POLL_S = 60
# GitHub's compare lists at most this many files, so a longer change cannot be compared.
COMPARE_CAP = 300


@dataclass(frozen=True)
class PullState:
    """What GitHub says about a PR at one moment.

    Attributes:
        state: `OPEN`, `MERGED` or `CLOSED`.
        head: the head SHA.
        base: the branch the PR merges into.
        ci: the CI gate's verdict on `head`; a gate that has not reported is pending.
        soaked: whether `head`'s soak status allows a retry (`renovate_floor.soak_kept`).
        same_update: whether `head` changes exactly the lines the refused head changed.
    """

    state: str
    head: str
    base: str
    ci: CIVerdict = CIVerdict.PENDING
    soaked: bool = False
    same_update: bool = False


def update_lines(compared: object) -> dict[str, tuple[list[str], list[str]]] | None:
    """The lines each file of a REST compare answer removes and adds, by path.

    None when the answer does not show them all: a file GitHub sent no patch for, which a large
    or a binary change is, or a list at `COMPARE_CAP`.

    Raises:
        ValueError: the answer is not a compare answer.
    """
    files = compared.get("files") if isinstance(compared, dict) else None
    if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
        raise ValueError("the answer lists no files")
    lines = {}
    for entry in files:
        patch = entry.get("patch")
        if not isinstance(patch, str):
            return None
        lines[str(entry.get("filename"))] = changed_lines(patch)
    return lines if 0 < len(files) < COMPARE_CAP else None


class Step(NamedTuple):
    """Whether the wait is over, and what the head still lacks; "" when it may be tried."""

    over: bool
    lacks: str


def judge(pull: PullState | None, refused_head: str) -> Step:
    """What `pull` means for a retry of a PR whose `refused_head` was stale.

    `pull` is None when GitHub's answer could not be read, which is never ready.
    """
    if pull is None:
        return Step(False, "GitHub's answer about the PR is unreadable")
    if pull.state != "OPEN":
        return Step(True, f"the PR is {pull.state}")
    if pull.head == refused_head:
        return Step(False, "Renovate has not rebuilt the branch")
    head = pull.head[:8]
    if pull.ci is CIVerdict.FAIL:
        return Step(True, f"CI failed on the rebuilt head {head}")
    if pull.ci is CIVerdict.PENDING:
        return Step(False, f"CI has not finished on the rebuilt head {head}")
    # DECIDED: a PR that never had a soak status may land on its retry, as it may on a first
    # landing, and one whose rebuild lost the status may not (operator, 2026-12-24).
    if not pull.soaked:
        return Step(True, f"the rebuilt head {head} has no passed {SOAK_CONTEXT}")
    if not pull.same_update:
        return Step(
            True, f"the rebuilt head {head} is not the update the session nominated"
        )
    return Step(True, "")


class Remedy(NamedTuple):
    """How the work between a refused landing and its retry ended.

    Attributes:
        retried: whether the refusal counts as retried: the lander may start again, or Renovate
            was asked to rebuild the branch.
        problem: why the lander may not start again; "" when it may.
    """

    retried: bool
    problem: str


def wait_out(
    step: Callable[[], Step],
    wait_s: float,
    limit: str,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> str:
    """Take `step` until it is over; what the PR lacks then, "" when it may be tried.

    Waits at most `wait_s`, which `limit` names in the answer, and never past the run's
    `deadline`.
    """
    give_up = min(deadline, clock() + wait_s)
    while True:
        over, lacks = step()
        left = give_up - clock()
        if over:
            passed = clock() >= deadline
            return lacks or ("the run's deadline passed" if passed else "")
        if left <= 0:
            reached = "the run's deadline" if give_up == deadline else limit
            return f"{lacks} after {reached}"
        sleep(min(POLL_S, left))


def refresh(pr: int, repo_dir: str, tools: AgentTools) -> tuple[bool, str]:
    """Ask Renovate to refresh the PR's branch, with the clone's own rebase script and venv.

    The script reads the repository from its working directory, and exits 3 without asking for a
    PR still in its waiting period.
    """
    python = os.path.join(repo_dir, ".venv", "bin", "python")
    rc, out = tools.run(
        [python, "scripts/dev/renovate_rebase.py", str(pr)], cwd=repo_dir
    )
    said = out.strip()[:200]
    return rc == 0, said if rc == 0 else f"renovate_rebase.py exited {rc}: {said}"


def gh_json(tools: AgentTools, *argv: str) -> object:
    """What `gh <argv>` answered, parsed. Raises ValueError when it failed or is not JSON."""
    rc, out = tools.run(["gh", *argv])
    if rc != 0:
        raise ValueError(f"gh exited {rc}")
    return json.loads(out)


def read_pull(pr: int, repo: str, tools: AgentTools) -> PullState:
    """The PR's state, head and base. Raises ValueError when GitHub's answer names no such PR."""
    fields = "state,headRefOid,baseRefName"
    view = gh_json(tools, "pr", "view", str(pr), "--repo", repo, "--json", fields)
    if not isinstance(view, dict):
        raise ValueError("the answer is not a PR")
    named = [str(view.get(field) or "") for field in fields.split(",")]
    if not all(named):
        raise ValueError("the answer names no state, head or base")
    state, head, base = named
    return PullState(state, head, base)


def ci_gate_runs(head: str, repo: str, tools: AgentTools) -> list[dict]:
    """Every REST check-run of the CI gate on `head`. Raises ValueError on an unreadable answer."""
    query = f"check_name={quote(CI_GATE_NAME)}&per_page=100"
    runs = gh_json(tools, "api", f"repos/{repo}/commits/{head}/check-runs?{query}")
    if not isinstance(runs, dict) or not isinstance(runs.get("check_runs"), list):
        raise ValueError("the answer lists no check-runs")
    return runs["check_runs"]


def _statuses(answer: object) -> list[CommitStatus]:
    if not isinstance(answer, list):
        raise ValueError("the answer lists no statuses")
    return parse_commit_statuses(answer)


def _read(pr: int, refused_head: str, repo: str, tools: AgentTools) -> PullState | None:
    """The PR as `judge` needs it, or None when any answer cannot be read.

    Each question about the new head is asked only once the one before it has passed.
    """

    def api(path: str) -> object:
        return gh_json(tools, "api", f"repos/{repo}/{path}")

    try:
        pull = read_pull(pr, repo, tools)
        if pull.state != "OPEN" or pull.head == refused_head:
            return pull
        runs = ci_gate_runs(pull.head, repo, tools)
        ci = ci_verdict(parse_check_runs(runs), {CI_GATE_NAME})
        if ci is not CIVerdict.PASS:
            return replace(pull, ci=ci)
        old_soak, new_soak = (
            _statuses(api(f"commits/{head}/statuses?per_page=100"))
            for head in (refused_head, pull.head)
        )
        nominated, rebuilt = (
            update_lines(api(f"compare/{pull.base}...{head}"))
            for head in (refused_head, pull.head)
        )
        return replace(
            pull,
            ci=ci,
            soaked=soak_kept(old_soak, new_soak),
            same_update=nominated is not None and nominated == rebuilt,
        )
    except ValueError:
        return None


def rebuild(
    pr: int,
    refused_head: str,
    repo: str,
    repo_dir: str,
    tools: AgentTools,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> Remedy:
    """Have Renovate rebuild the PR's stale branch, and wait for a head that may be tried.

    Waits at most `WAIT_S`, and never past `deadline`. A failed read is read again until then.
    """
    asked, said = refresh(pr, repo_dir, tools)
    if not asked:
        return Remedy(False, said)
    problem = wait_out(
        lambda: judge(_read(pr, refused_head, repo, tools), refused_head),
        WAIT_S,
        f"{WAIT_S // 60} minutes",
        deadline,
        clock,
        sleep,
    )
    return Remedy(True, problem)
