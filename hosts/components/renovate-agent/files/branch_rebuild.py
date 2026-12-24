"""Ask Renovate to rebuild a PR's branch on master, and wait for a rebuilt head that may land.

`refresh` ticks Renovate's rebase box and returns. `rebuild` ticks it for a PR whose head a
landing refused as stale, then waits for Renovate to push a new head and for that head's CI.

The box, and never GitHub's update-branch call. An update pushes a merge commit under the
caller's own account: the lander's pusher check then asks for the operator's approval, the new
head carries no `renovate/stability-days` status, and Renovate stops updating a branch somebody
else pushed to. A rebuild is Renovate's own push.

Nothing here decides that a PR may land. The runner starts the lander again on the rebuilt head,
and the lander runs every one of its checks there. Stdlib only, like the rest of the agent.
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from agent_toolbox import AgentTools
from ci_verdict import CI_GATE_NAME, CIVerdict, RunState, ci_verdict, parse_rollup
from renovate_floor import SOAK_CONTEXT

# Covers Renovate's push and the new head's CI, so a tick Renovate ignores cannot hold the run's
# other nominations until its deadline.
WAIT_S = 3600
POLL_S = 60


@dataclass(frozen=True)
class PullState:
    """What GitHub says about a PR at one moment.

    Attributes:
        state: `OPEN`, `MERGED` or `CLOSED`.
        head: the head SHA.
        ci: the CI gate's verdict on `head`; a gate that has not reported is pending.
        soaked: whether `head` carries a passed soak status. The lander checks who posted it.
    """

    state: str
    head: str
    ci: CIVerdict
    soaked: bool

    @classmethod
    def parse(cls, answer: str) -> PullState:
        """`gh pr view --json state,headRefOid,statusCheckRollup`'s answer.

        Raises:
            ValueError: the answer is not JSON of that shape, or names no state or head.
        """
        pr = json.loads(answer)
        if not isinstance(pr, dict):
            raise ValueError("the answer is not a JSON object")
        state, head = pr.get("state"), pr.get("headRefOid")
        if not (isinstance(state, str) and isinstance(head, str) and state and head):
            raise ValueError("the answer names no state or no head")
        checks = parse_rollup(pr.get("statusCheckRollup"))
        soaks = [c.state for c in checks if c.name == SOAK_CONTEXT]
        return cls(
            state=state,
            head=head,
            ci=ci_verdict(checks, {CI_GATE_NAME}),
            soaked=bool(soaks) and all(s is RunState.PASS for s in soaks),
        )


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
    # DECIDED: the operator's bound for a retry (2026-12-24) is that an absent soak status does not
    # pass, although a first landing admits a PR that never had one.
    if not pull.soaked:
        return Step(True, f"the rebuilt head {head} has no passed {SOAK_CONTEXT}")
    return Step(True, "")


class Rebuilt(NamedTuple):
    """How a rebuild ended.

    Attributes:
        asked: whether Renovate was asked for one.
        problem: why the PR may not be tried again; "" when it may.
    """

    asked: bool
    problem: str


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


def _read(pr: int, repo: str, tools: AgentTools) -> PullState | None:
    fields = "state,headRefOid,statusCheckRollup"
    rc, out = tools.run(["gh", "pr", "view", str(pr), "--repo", repo, "--json", fields])
    try:
        return PullState.parse(out) if rc == 0 else None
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
) -> Rebuilt:
    """Have Renovate rebuild the PR's stale branch, and wait for a head that may be tried.

    Waits at most `WAIT_S`, and never past `deadline`. A failed read is read again until then.
    """
    asked, said = refresh(pr, repo_dir, tools)
    if not asked:
        return Rebuilt(False, said)
    give_up = min(deadline, clock() + WAIT_S)
    while True:
        over, lacks = judge(_read(pr, repo, tools), refused_head)
        if over:
            return Rebuilt(True, lacks)
        left = give_up - clock()
        if left <= 0:
            limit = (
                "the run's deadline"
                if give_up == deadline
                else f"{WAIT_S // 60} minutes"
            )
            return Rebuilt(True, f"{lacks} after {limit}")
        sleep(min(POLL_S, left))
