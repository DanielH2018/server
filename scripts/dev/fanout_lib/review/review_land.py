"""The review pipeline's landing: `land.sh` run by the pipeline, the model resumed only on need.

WHY. The pipeline starts the landing and waits on it, and resumes the implementer only for a
verdict that needs judgement: `RESUME_VERDICTS`. A model that runs `land.sh --detach &&
cc-wait land <n>` itself gets the mechanics wrong (exit-75 re-runs, a bad cc-wait source), and
a session holding its turn open through CI and the promotion keeps the batch's 2 GiB
reservation, which bounds fan-out width.

THE COMMANDS run under `bash -l`, because the model ran them from its Bash tool, which loads
the login profile, and the unit does not. The `claude` agent user's profile sets
`LAND_HANDOFF_UNIT` on each host, without which its `land.sh` tries to merge as a user that
cannot.

A REFUSAL THAT CLEARS BY ITSELF is landed again here, up to `LAND_ATTEMPTS` times. The agent
user's lander runs the host's own checkout and refuses as `checkout-behind` until
`homelab-checkout-sync` brings it up to master, which takes a master CI run and a pass of that
10-minute timer.

DECIDED: `land.sh` runs from a fresh detached worktree at the target's base, not the batch
worktree, because `land.sh` refuses to run once master has changed its own landing code since
the batch was launched.

PARKING. A landing that another PR's `DEPLOY_HOLD` stopped is neither this batch's to fix
nor a question for a person: `land_result.park_line` reads it from the `LAND-RESULT:` line, and the batch
ends `parked:`. It never waits in the unit for the hold to clear, which would spend the
unit's run time and keep its memory reservation. The sub-coordinator that owns the batch
re-lands it after `cc-wait landing-clear`.
"""

import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from deploy_tools.land_lib.detach import (
    UntrustedLogDir,
    batch_log_dir,
    result_fields,
    result_in,
)
from deploy_tools.land_lib.outcome import Verdict
from dev.fanout_lib import operator_waits
from dev.fanout_lib.land_result import (
    VERDICT_LINE,
    clears_by_itself,
    finished,
    last_verdict,
    park_line,
    reland_command,
)
from dev.fanout_lib.review.processes import Runner

LAND_SH = Path("scripts") / "deploy_tools" / "land.sh"
RESUME_VERDICTS = frozenset(
    {Verdict.UNHEALTHY, Verdict.DEPLOY_FAILED, Verdict.NEEDS_MANUAL_APPLY}
)
PR_CI_RED = "pr-ci-red"
MERGE_CONFLICT = "merge-conflict"
# cc-wait's "still running, re-run this wait". land.sh's own give-up reaches it as 3.
STILL_WAITING = 75
# `land.sh` waits up to about an hour; a landing started with less than this left on `RuntimeMaxSec`
# would outlive the wait, so it is skipped.
LAND_MARGIN_S = 90 * 60
# A wait started with less than this left on the unit's run time could be cut off mid-wait.
WAIT_MARGIN_S = 600
TAIL_LINES = 40
FETCH_RACE = "incorrect old value provided"
FETCH_ATTEMPTS = 3
# Each refusal posts to Discord (`homelab-claude-land@.service`'s OnFailure), so few long pauses
# cover the checkout's catch-up better than many short ones.
LAND_ATTEMPTS = 3
LAND_RETRY_PAUSE_S = 900


@dataclass
class Landing:
    """One landing's result, as the log it wrote records it.

    Attributes:
        rc: the exit code of the last command run: land.sh's when it refused to start,
            else cc-wait's, which is the landing's own code once the landing has ended.
        verdict: the VERDICT token, "" when the log holds none. A land.sh that refused to
            start prints its own, with a `LAND-RESULT:` line, when another landing of the PR
            is live.
        line: the whole VERDICT line, "" when the log holds none.
        tail: the last lines of the landing's log, or of land.sh's output when it refused.
        wait: the command that resumes the wait, for a landing still running at the deadline.
        checkout: the fresh checkout `land.sh` ran from, set only for a verdict in
            `RESUME_VERDICTS`, whose resumed implementer re-lands from it. The caller
            removes it with `release` once that session ends.
        result: the fields of the log's `LAND-RESULT:` line, empty when it holds none.
    """

    rc: int
    verdict: str = ""
    line: str = ""
    tail: str = ""
    wait: str = ""
    checkout: Path | None = None
    result: Mapping[str, str] = field(default_factory=dict)

    @property
    def parked(self) -> str:
        """`park_line` for this landing."""
        return park_line(self.result, self.line)

    @property
    def resumes(self) -> bool:
        """Whether the implementer is resumed: a `RESUME_VERDICTS` verdict that is not parked."""
        return self.verdict in RESUME_VERDICTS and not self.parked


def login(argv: list[str]) -> list[str]:
    return ["bash", "-lc", 'exec "$@"', "land", *argv]


def _tail(text: str) -> str:
    return "\n".join(text.strip().splitlines()[-TAIL_LINES:])


def _newest_log(log_dir: Path, pr: str) -> Path | None:
    # `detach.log_path` stamps each log, so the newest name is this landing's.
    logs = sorted(log_dir.glob(f"land{pr}-*.log"))
    return logs[-1] if logs else None


def _git(run: Runner, worktree: Path, *args: str) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(worktree), *args], None)


def _release(run: Runner, worktree: Path, path: Path) -> None:
    _git(run, worktree, "worktree", "remove", "--force", str(path))
    _git(run, worktree, "worktree", "prune")


def _fresh_checkout(
    run: Runner, worktree: Path, base: str, pr: str
) -> tuple[Path, str]:
    """A detached worktree at `base` for this PR's landing, and why it could not be made.

    It lives in the batch worktree's `.fanout` directory, which git ignores. It shares the
    batch worktree's refs, so the fetch here is the one `land.sh` compares against. Another
    worktree's fetch can move `origin/<base>` first, which git reports as `FETCH_RACE`, so a
    fetch that fails that way is retried up to `FETCH_ATTEMPTS` times and any other failure
    is returned at once.
    """
    path = worktree / ".fanout" / f"land-checkout-{pr}"
    _release(run, worktree, path)
    fetch = (
        "fetch",
        "--no-auto-maintenance",
        "--quiet",
        "origin",
        base.split("/", 1)[1],
    )
    done = _git(run, worktree, *fetch)
    for _ in range(FETCH_ATTEMPTS - 1):
        if done.returncode == 0 or FETCH_RACE not in done.stdout + done.stderr:
            break
        done = _git(run, worktree, *fetch)
    if done.returncode != 0:
        return path, _tail(done.stdout + done.stderr)
    added = _git(run, worktree, "worktree", "add", "--detach", str(path), base)
    if added.returncode != 0:
        return path, _tail(added.stdout + added.stderr)
    return path, ""


def land(
    run: Runner,
    worktree: Path,
    pr_url: str,
    time_left: Callable[[], float],
    base: str,
    sleep: Callable[[float], None] = time.sleep,
) -> Landing:
    """Land the PR, again after each refusal that clears by itself, and return the last landing.

    A new attempt starts only while `time_left()` leaves `LAND_MARGIN_S` for it.
    """
    landing = _land_once(run, worktree, pr_url, time_left, base)
    for _ in range(LAND_ATTEMPTS - 1):
        if not clears_by_itself(landing.result):
            break
        if time_left() < LAND_MARGIN_S + LAND_RETRY_PAUSE_S:
            break
        sleep(LAND_RETRY_PAUSE_S)
        landing = _land_once(run, worktree, pr_url, time_left, base)
    return landing


def _land_once(
    run: Runner,
    worktree: Path,
    pr_url: str,
    time_left: Callable[[], float],
    base: str,
) -> Landing:
    """Start the PR's landing from a fresh checkout of `base`, wait, and read its verdict.

    `land.sh` runs exactly once. A wait that exits 75 is re-run on its own while
    `time_left()` allows, and a landing still running past that is returned with `wait` set.
    The checkout is removed once the landing has ended. It is kept while the landing still
    runs, and after a verdict in `RESUME_VERDICTS`, for the resumed implementer's re-land.
    """
    pr = pr_url.rstrip("/").rsplit("/", 1)[-1]
    try:
        log_dir = batch_log_dir(worktree)
    except UntrustedLogDir as refused:
        return Landing(1, tail=str(refused))
    checkout, why = _fresh_checkout(run, worktree, base, pr)
    if why:
        _release(run, worktree, checkout)
        return Landing(1, tail=f"could not make a checkout at {base}:\n{why}")
    started = run(
        login(
            [
                str(checkout / LAND_SH), "--pr", pr, "--arm-merge", "--await-merge",
                "--detach", "--log-dir", str(log_dir),
            ]
        ),
        None,
    )  # fmt: skip
    if started.returncode != 0:
        _release(run, worktree, checkout)
        output = started.stdout + started.stderr
        refused = VERDICT_LINE.search(output)
        return Landing(
            started.returncode,
            verdict=refused.group(1) if refused else "",
            line=refused.group(0) if refused else "",
            tail=_tail(output),
            result=result_fields(output) or {},
        )
    wait = ["cc-wait", "land", pr, "--log-dir", str(log_dir)]
    waited = run(login(wait), None)
    while waited.returncode == STILL_WAITING and time_left() > WAIT_MARGIN_S:
        waited = run(login(wait), None)
    log = _newest_log(log_dir, pr)
    text = log.read_text(errors="replace") if log else ""
    verdict, line = last_verdict(text)
    landing = Landing(
        waited.returncode,
        verdict=verdict,
        line=line,
        tail=_tail(text or waited.stdout + waited.stderr),
        wait=" ".join(wait) if waited.returncode == STILL_WAITING else "",
        result=(result_in(log) if log else None) or {},
    )
    if landing.resumes:
        landing.checkout = checkout
    elif waited.returncode != STILL_WAITING:
        _release(run, worktree, checkout)
    return landing


def release(run: Runner, worktree: Path, landing: Landing) -> None:
    """Remove the checkout a landing kept for its resumed implementer's re-land."""
    if landing.checkout:
        _release(run, worktree, landing.checkout)


def out_of_time(pr: str) -> dict:
    """The batch's final report when the review phases left too little run time to land."""
    text = (
        "needs input: the review phases left too little of the unit's run "
        f"time to land safely; land {pr} by hand."
    )
    return {"type": "result", "is_error": False, "result": f"{text}\n{pr}"}


def left_reviewed(pr: str, fixed: str, head: str, hold: str) -> dict:
    """The batch's final report for a reviewed fix whose PR `hold` keeps from landing.

    Args:
        pr: the PR's URL.
        fixed: what the resumed implementer made, such as "conflict resolution".
        head: the head the review read.
        hold: the record's `land_hold`. One that waits on the operator is named first and
            carries no landing command.
    """
    passed = f"{fixed} of {pr} passed its review at head {head[:8]}"
    if operator_waits.reason_of(hold) == "operator-step":
        text = (
            "needs input: pass its operator step to the operator before anyone lands it: "
            f"{hold}. The {passed}."
        )
    else:
        number = pr.rstrip("/").rsplit("/", 1)[-1]
        text = (
            f"needs input: the {passed}, and the pipeline did not land it: {hold}. "
            f"Land it with `{reland_command(number)}`."
        )
    return {"type": "result", "is_error": False, "result": f"{text}\n{pr}"}


def report(pr: str, landing: Landing) -> dict:
    """The batch's final report for a landing the implementer is not resumed for.

    A finished landing reads `done` in `status`: the VERDICT line and the PR URL. A parked
    one reads `parked`, which its sub-coordinator re-lands. Anything else is a `needs input:`
    line, because no session is left to act on it.
    """
    if landing.wait:
        text = f"needs input: the landing of {pr} is still running; wait with `{landing.wait}`"
    elif landing.parked:
        text = f"{landing.parked}\n{landing.line}"
    elif not landing.line:
        text = (
            f"needs input: land.sh printed no VERDICT for {pr} (exit {landing.rc}):\n"
            f"{landing.tail}"
        )
    elif not finished(landing.result, landing.verdict):
        text = f"needs input: the landing of {pr} stopped short.\n{landing.line}"
    else:
        text = landing.line
    return {"type": "result", "is_error": False, "result": f"{text}\n{pr}"}
