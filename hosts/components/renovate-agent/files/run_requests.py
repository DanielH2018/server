"""Carry out the GitHub writes a session asked for, treating its request files as untrusted.

The Renovate session reads GitHub with a read-only token and
cannot close, comment on, re-run or refresh a PR itself. It writes one JSON file per request into
`REQUESTS_DIR` under the state directory instead, and the runner carries the requests out
with its own token once the session has ended:

    {"action": "close", "pr": 71, "body": "Superseded by #80."}
    {"action": "comment", "pr": 71, "body": "..."}
    {"action": "rerun", "pr": 71}
    {"action": "refresh", "pr": 71}
    {"action": "land", "pr": 71}
    {"action": "land", "pr": 1717, "repo": "dotfiles"}

`repo` names the repository the PR is in, and a request without it means the server repository.
The runner's token writes to that one alone, so a dotfiles PR takes only a `land` request.

A `land` request nominates a PR; the session never lands one. After the other requests, the runner
starts the PR's lander (`renovate_repos.LANDERS`) for each nomination in file order, one at a time,
and grades how each ended. It goes on after `settled`, `nothing-to-deploy`, `unsynced` or a refusal
before any merge, the lander's own or land.sh's. The lander marks that refusal by starting its
verdict line with `REFUSED: `. After anything else the runner starts no further landing in that PR's
repository, and the other repository's landings go on. It drops a nomination past the run's landing
cap, one for a PR the run closed, and any once the run's deadline has passed.

A `refresh` request asks Renovate to rebuild the PR's branch on master, through the repo's
`scripts/dev/renovate_rebase.py`. Refreshes go last, so that the branch is built on what the run
landed, and nothing waits for one: the PR lands on a later day.

Two refusals are retried at once, each at most once per PR, in either order:

- Master changed one of the PR's files. `branch_rebuild.py` has Renovate rebuild the branch and
  waits for the new head's CI.
- The primary checkout's landing code is older than master's. `checkout_wait.py` waits for
  homelab-checkout-sync to bring the checkout up to date, and the head stays the same.

Both wait inside the run's deadline, and then the lander starts again and repeats all its checks. A
retry that ends without a landing is graded like any other, and one that never starts merged
nothing, so the run goes on. It takes no second place under the landing cap.

A session that was stopped may have left a request for a PR it had not finished checking, so
after one the runner starts no landing and no refresh. It still carries out the other requests.

A request is read only when it is a regular file under `MAX_BYTES`, opened without following
a link and without blocking, so a symlink, a FIFO or a device node is refused rather than
read. A request for a PR outside its repository's census of open Renovate PRs is dropped. Every
outcome, done or refused, is one line of `REQUEST_LOG`. Stdlib only, like the rest of the
agent.
"""

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import NamedTuple

from agent_toolbox import BEHIND, REFUSED, STALE, UNSYNCED, AgentTools
from branch_rebuild import Remedy, rebuild, refresh
from checkout_wait import CheckoutWait
from host_lib import UnitEnd, read_regular, start_unit
from renovate_repos import LANDERS, SERVER, PRRef

REQUESTS_DIR = "requests"
REQUEST_LOG = "requests.jsonl"
MAX_BYTES = 16 * 1024
MAX_REQUESTS = 50
MAX_BODY = 4000
# land.sh's VERDICT: states after which the next nomination may land.
GOES_ON = ("settled", "nothing-to-deploy")
# The refusals a retry may clear, in the digest's words.
STALE_BASE = "a stale base"
STALE_CODE = "stale landing code"
_STALE_HEAD = re.compile(re.escape(STALE) + r"(?P<head>[0-9a-f]{40}): ")
_BEHIND = re.compile(
    re.escape(BEHIND) + r"(?P<needs>[0-9a-f]{40}) at (?P<head>[0-9a-f]{40}): "
)


@dataclass(frozen=True)
class Outcome:
    """What became of one request file.

    `retried` holds `STALE_BASE`, `STALE_CODE` or both for a landing the runner retried, in order;
    `detail` then says how the last retry ended.
    """

    name: str
    done: bool
    detail: str
    action: str = ""
    pr: int = 0
    retried: tuple[str, ...] = ()
    repo: str = SERVER

    @property
    def ref(self) -> PRRef:
        return PRRef(self.repo, self.pr)


class Request(NamedTuple):
    """One valid request."""

    action: str
    ref: PRRef
    body: str


def parse(data: bytes, census: Mapping[str, set[int]]) -> Request:
    """The request in `data`, or raise ValueError naming what is wrong with it.

    `census` holds the open Renovate PRs the run counted, by repository.
    """
    try:
        request = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("not JSON") from exc
    if not isinstance(request, dict):
        raise ValueError("not a JSON object")
    action, pr = request.get("action"), request.get("pr")
    repo = request.get("repo", SERVER)
    if not isinstance(repo, str) or repo not in LANDERS:
        raise ValueError(f"repo {repo!r} is not one of {', '.join(LANDERS)}")
    actions = LANDERS[repo].actions
    if action not in actions:
        raise ValueError(
            f"action {action!r} is not one of {', '.join(actions)} for {repo}"
        )
    counted = census.get(repo, set())
    if not isinstance(pr, int) or isinstance(pr, bool) or pr not in counted:
        raise ValueError(f"PR {pr!r} is not an open Renovate PR this run counted")
    body = request.get("body", "")
    if action in ("close", "comment"):
        if not isinstance(body, str) or not body.strip() and action == "comment":
            raise ValueError("a comment needs a non-empty string body")
        if len(body) > MAX_BODY:
            raise ValueError(f"its body is over {MAX_BODY} characters")
    return Request(action, PRRef(repo, pr), body)


def _carry_out(request: Request, repo: str, tools: AgentTools) -> tuple[bool, str]:
    pr, action = str(request.ref.number), request.action
    if action == "comment":
        argv = ["gh", "pr", "comment", pr, "--repo", repo, "--body", request.body]
    elif action == "close":
        argv = ["gh", "pr", "close", pr, "--repo", repo]
        if request.body:
            argv += ["--comment", request.body]
    else:
        return _rerun(pr, repo, tools)
    rc, out = tools.run(argv)
    return rc == 0, "done" if rc == 0 else f"gh exited {rc}: {out.strip()[-200:]}"


def _rerun(pr: str, repo: str, tools: AgentTools) -> tuple[bool, str]:
    """Re-run the failed workflow runs at the PR's head."""
    rc, out = tools.run(
        ["gh", "pr", "view", pr, "--repo", repo, "--json", "headRefOid"]
    )
    try:
        head = json.loads(out)["headRefOid"] if rc == 0 else ""
    except json.JSONDecodeError, KeyError, TypeError:
        head = ""
    if not head:
        return False, "cannot read the PR's head"
    rc, out = tools.run(
        [
            "gh", "run", "list", "--repo", repo, "--commit", head,
            "--status", "failure", "--json", "databaseId",
        ]
    )  # fmt: skip
    try:
        runs = [r["databaseId"] for r in json.loads(out)] if rc == 0 else None
    except json.JSONDecodeError, KeyError, TypeError:
        runs = None
    if runs is None:
        return False, "cannot list the head's runs"
    for run_id in runs:
        rc, out = tools.run(
            ["gh", "run", "rerun", str(run_id), "--failed", "--repo", repo]
        )
        if rc != 0:
            return False, f"gh run rerun {run_id} exited {rc}"
    return True, f"re-ran {len(runs)} failed run(s)"


class Retryable(NamedTuple):
    """A refusal that a retry may clear.

    Attributes:
        cause: `STALE_BASE` or `STALE_CODE`.
        head: the head the lander refused.
        needs: for `STALE_CODE`, the commit the primary checkout has to carry; "" otherwise.
    """

    cause: str
    head: str
    needs: str = ""


class LandGrade(NamedTuple):
    """How a lander ended: whether it landed, whether the run goes on, and why.

    `retryable` is set for a refusal that a retry may clear.
    """

    landed: bool
    go_on: bool
    detail: str
    retryable: Retryable | None = None


def grade(end: UnitEnd, verdict: str) -> LandGrade:
    """Grade a lander unit that ended as `end` and wrote `verdict`.

    `success` and `exit-code` mean the lander finished and wrote its file; any other systemd
    `Result`, or a file still reading `PENDING`, means it was stopped before it wrote an outcome.
    A refusal merged nothing exactly when the lander started its line with `REFUSED`: land.sh
    prints `VERDICT: refused` for a PR that did merge too. The exit status cannot say it. The
    unit counts a refusal as a success, so systemd unloads it, and a later `systemctl show`
    reports status 0.
    """
    line = verdict.strip().rsplit("\n", 1)[-1]
    if end.result not in ("success", "exit-code"):
        return LandGrade(
            False,
            False,
            f"systemd stopped the lander (Result={end.result or 'unknown'})",
        )
    if line.startswith(REFUSED):
        retryable = None
        if stale := _STALE_HEAD.match(line):
            retryable = Retryable(STALE_BASE, stale["head"])
        elif behind := _BEHIND.match(line):
            retryable = Retryable(STALE_CODE, behind["head"], behind["needs"])
        return LandGrade(False, True, line, retryable)
    state = (
        line.removeprefix("VERDICT: ").split(" ", 1)[0]
        if line.startswith("VERDICT: ")
        else ""
    )
    if state in GOES_ON or line.startswith(UNSYNCED):
        return LandGrade(True, True, line)
    return LandGrade(False, False, line or "the lander left no verdict")


def _land(
    pr: PRRef,
    tools: AgentTools,
    timeout: int,
) -> LandGrade:
    """Start the lander for `pr`, wait for it, and grade how it ended."""
    lander = LANDERS[pr.repo]
    end = start_unit(f"{lander.template}@{pr.number}.service", tools.run, timeout)
    if end.result == "deadline":
        # The lander keeps running in its own unit; only this wait ended.
        return LandGrade(False, False, "still running at the run's deadline")
    verdict = tools.read_file(os.path.join(lander.verdict_dir, f"{pr.number}.verdict"))
    if not verdict:
        return LandGrade(
            False, False, "the lander's verdict file is missing, empty or unreadable"
        )
    return grade(end, verdict[:4096])


def _land_retrying(
    pr: PRRef,
    land: Callable[[PRRef], LandGrade],
    remedy: Callable[[int, Retryable], Remedy],
) -> tuple[LandGrade, tuple[str, ...]]:
    """Land `pr`, and again after each cause a retry may clear; the grade, and the causes retried.

    `remedy` is called at most once per cause, so `land` runs at most three times. A retry that
    cannot start merged nothing, so the run goes on. Only land.sh's refusals are retryable, so
    `remedy` always gets a PR of the server repository.
    """
    graded, after = land(pr), ""
    retried: tuple[str, ...] = ()
    while (refusal := graded.retryable) and refusal.cause not in retried:
        remedied = remedy(pr.number, refusal)
        if not remedied.retried:
            before = f"{after}, then " if after else ""
            why = f"{before}refused for {refusal.cause} and not retried: {remedied.problem}"
            return LandGrade(False, True, why), retried
        retried += (refusal.cause,)
        after = f"retried after {' and '.join(retried)}"
        if remedied.problem:
            why = f"{after} and refused: {remedied.problem}"
            return LandGrade(False, True, why), retried
        graded = land(pr)
    if after:
        graded = graded._replace(detail=f"{after}: {graded.detail}")
    return graded, retried


def _land_all(
    nominated: list[tuple[str, PRRef]],
    closed: set[PRRef],
    tools: AgentTools,
    max_lands: int,
    deadline: float,
    clock: Callable[[], float],
    remedy: Callable[[int, Retryable], Remedy],
) -> tuple[list[Outcome], set[PRRef]]:
    """Land each nomination in turn; the outcomes, and the PRs a landing may have merged.

    `remedy` clears the cause of a refusal so that the lander may start again. A retry does not
    count against `max_lands`, which the repositories share. A landing that goes wrong stops the
    later ones in its own repository only.
    """
    outcomes: list[Outcome] = []
    maybe_merged: set[PRRef] = set()
    started = 0
    stopped: dict[str, str] = {}

    def land(pr: PRRef) -> LandGrade:
        return _land(pr, tools, max(1, int(deadline - clock())))

    for name, pr in nominated:
        if pr in closed:
            detail = "not landed: the run closed it"
        elif pr.repo in stopped:
            detail = f"not landed: {stopped[pr.repo]}"
        elif started >= max_lands:
            detail = f"not landed: over the run's {max_lands} landings"
        elif clock() >= deadline:
            detail = "not landed: the run's deadline passed"
        else:
            started += 1
            graded, retried = _land_retrying(pr, land, remedy)
            detail = graded.detail
            if graded.landed or not graded.go_on:
                maybe_merged.add(pr)
            if not graded.go_on:
                stopped[pr.repo] = f"{pr} stopped the run: {detail}"
            outcomes.append(
                Outcome(
                    name, graded.landed, detail, "land", pr.number, retried, pr.repo
                )
            )
            continue
        outcomes.append(Outcome(name, False, detail, "land", pr.number, repo=pr.repo))
    return outcomes, maybe_merged


def _refresh_all(
    stale: list[tuple[str, PRRef]],
    gone: set[PRRef],
    rebuilt: set[PRRef],
    repo_dir: str,
    tools: AgentTools,
    deadline: float,
    clock: Callable[[], float],
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for name, pr in stale:
        if pr in gone:
            done, detail = (
                False,
                "not refreshed: the run closed it or may have merged it",
            )
        elif pr in rebuilt:
            done, detail = False, "not refreshed: its landing's retry already asked"
        elif clock() >= deadline:
            done, detail = False, "not refreshed: the run's deadline passed"
        else:
            done, detail = refresh(pr.number, repo_dir, tools)
        outcomes.append(Outcome(name, done, detail, "refresh", pr.number, repo=pr.repo))
    return outcomes


def carry_out(
    requests_dir: str,
    census: Mapping[str, set[int]],
    repo: str,
    repo_dir: str,
    tools: AgentTools,
    state_dir: str,
    max_lands: int,
    deadline: float,
    session_stopped: bool,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> list[Outcome]:
    """Read every request in `requests_dir`, carry out the valid ones and log each outcome.

    `census` holds the open Renovate PRs the run counted, by repository name. `repo` is the server
    repository's `owner/name` and `repo_dir` its clone.

    Landings follow every close, comment and rerun, under `max_lands` and `deadline`, and
    refreshes follow the landings. After a `session_stopped` neither is started.
    """
    outcomes: list[Outcome] = []
    nominated: list[tuple[str, PRRef]] = []
    stale: list[tuple[str, PRRef]] = []
    waiting = {"land": nominated, "refresh": stale}
    try:
        dir_fd = os.open(requests_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        outcomes.append(
            Outcome("", False, f"cannot open {requests_dir}: {exc.strerror}")
        )
    else:
        try:
            names = sorted(os.listdir(dir_fd))
            for index, name in enumerate(names):
                if index >= MAX_REQUESTS:
                    outcomes.append(
                        Outcome(name, False, f"over {MAX_REQUESTS} requests")
                    )
                    continue
                try:
                    request = parse(read_regular(dir_fd, name, MAX_BYTES), census)
                except ValueError as exc:
                    outcomes.append(Outcome(name, False, f"refused: {exc}"))
                    continue
                if (queue := waiting.get(request.action)) is not None:
                    if request.ref not in [pr for _, pr in queue]:
                        queue.append((name, request.ref))
                    continue
                done, detail = _carry_out(request, repo, tools)
                outcomes.append(
                    Outcome(name, done, detail, request.action, request.ref.number)
                )
        finally:
            os.close(dir_fd)
    closed = {o.ref for o in outcomes if o.action == "close" and o.done}
    if session_stopped:
        outcomes += [
            Outcome(
                name,
                False,
                "not done: the session was stopped",
                action,
                pr.number,
                repo=pr.repo,
            )
            for action, queue in waiting.items()
            for name, pr in queue
        ]
    else:
        checkout = CheckoutWait(repo, tools, deadline, clock, sleep)

        def remedy(pr: int, refusal: Retryable) -> Remedy:
            if refusal.cause == STALE_CODE:
                return checkout.catch_up(pr, refusal.head, refusal.needs)
            return rebuild(
                pr, refusal.head, repo, repo_dir, tools, deadline, clock, sleep
            )

        lands, merged = _land_all(
            nominated,
            closed,
            tools,
            max_lands,
            deadline,
            clock,
            remedy,
        )
        outcomes += lands
        rebuilt = {o.ref for o in lands if STALE_BASE in o.retried}
        outcomes += _refresh_all(
            stale, closed | merged, rebuilt, repo_dir, tools, deadline, clock
        )
    stamp = int(time.time())
    with open(os.path.join(state_dir, REQUEST_LOG), "a", encoding="utf-8") as log_file:
        for o in outcomes:
            line = {"at": stamp, "file": o.name, "action": o.action}
            line |= {"repo": o.repo, "pr": o.pr}
            line |= {"done": o.done, "retried": o.retried, "detail": o.detail}
            log_file.write(json.dumps(line) + "\n")
    return outcomes
