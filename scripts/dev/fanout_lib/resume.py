"""Decide whether a finished batch is resumed for its last landing: `fanout.py place resume`.

WHY. A review batch resumes its own implementer when the landing it ran ends
`merge-conflict` (`review/conflict_resume.py`) or `pr-ci-red` (`review/review_ci.py`). A PR
the pipeline does not land is landed by hand after the unit has stopped, so either verdict
there finds no unit. `place resume` starts one that runs the resume, a review of what it
pushed and the landing (`review/ci_resume.py` for a red run), and this module is what it
checks first.

WHAT IT READS. One call on the batch's host for the unit's state, the worktree, the batch's
own landing log and the files that conflict; the forge for the PR; one call on the landing
locks' host for a live landing of the PR.

A HELD PR. The unit it starts runs nothing for a PR its last review held until a landing
newer than that hold has run (`review/review.py:Pipeline.run_resume`).

WHERE THE VERDICT COMES FROM. `land.sh --detach` writes `land<pr>-<stamp>.log`, and the
stamp sorts by time. The newest of these is the PR's last landing:

- the batch's own, in `detach.batch_log_path` of its worktree, which outlives the worktree;
- a session's own `land.sh`, in `detach.default_log_dir()`, which is where `cc-wait land`
  looks for it. That is the directory of the session that runs `place resume`, so the
  command finds a landing its caller started;
- the server lander's, for a batch that runs as the agent user. `reland_command` starts that
  landing over ssh as the same user on the landing host, so its log is in that user's directory.

`--log` names a log anywhere else, and then no other is read. A log with another name has the
time of the first timed line the landing printed (`outcome.say`). A file's own times are never
read, because a copy of an old log would look newer than a hold. The verdict is the
`LAND-RESULT:` line's `verdict` field, or the last `VERDICT:` line of a log with none.

THE BOUND. `MAX_RESUMES` per batch of either kind, counted in the manifest as
`Batch.conflict_resumes`. A resume whose report says it ran nothing (`RAN_NOTHING`) is taken
back off the count by the next one.
"""

import argparse
import json
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from deploy_tools.land_lib import detach, lock_files
from dev.fanout_lib import launch as launch_mod
from dev.fanout_lib import launch_lock, sizing
from dev.fanout_lib import manifest as manifest_mod
from dev.fanout_lib.batch_state import RAN_NOTHING
from dev.fanout_lib.land_result import FINISHED_VERDICTS, last_verdict, reland_command
from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.review.api import MERGE_CONFLICT, PR_CI_RED
from dev.fanout_lib.target import (
    SERVER,
    SERVER_TARGET,
    server_target,
    snapshot_root,
    worktree_path,
)
from dev.fanout_lib.transport import Tools, registered_keys
from dev.fanout_lib.unit_state import unit_props_command
from lib.cli_help import error
from lib.inventory_lists import LANDING_HOST
from lib.exit_codes import (
    FANOUT_PLACE_FAILED,
    FANOUT_PLACE_LOCK_TIMEOUT,
    FANOUT_PLACE_NO_SIGNING_HOST,
    FANOUT_PLACE_NOTHING_PLACED,
    FANOUT_PLACE_OK,
)

# A PR that conflicts a third time is changing files master keeps changing.
MAX_RESUMES = 2
RESUMED_VERDICTS = frozenset({MERGE_CONFLICT, PR_CI_RED})
READ_TIMEOUT_S = 60.0
LOCK_TIMEOUT_S = 30.0
_STAMP = re.compile(r"land\d+-(\d{8}-\d{6})\.log$")
# The time that opens a line `land_lib.outcome.say` prints with `at`.
_TIMED_LINE = re.compile(r"(?m)^  (\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z ")
_ACTIVE = re.compile(r"(?m)^ActiveState=(\S+)")
_SECTION = re.compile(r"(?m)^--- (tree|idle|landing|conflicts)\n")
_LIVE = frozenset({"active", "activating", "deactivating"})

# Beyond `launch.SNAPSHOT_PATHS`: the files a pipeline reads from its source root at start
# (`batch_run.BatchRun.__init__`) and the trees its held hooks read.
RESUME_SNAPSHOT_PATHS = (
    *launch_mod.SNAPSHOT_PATHS,
    ".claude/hooks",
    ".claude/settings.json",
    ".claude/rules",
    ".claude/agents",
    "hosts",
    "CLAUDE.md",
    "prek.toml",
)


@dataclass(frozen=True)
class LandingLog:
    """One landing of the PR, as the log it wrote records it.

    Attributes:
        where: the log's path, led by `<host>:` when it is on the batch's host.
        text: the log's text, or its `VERDICT:` and `LAND-RESULT:` lines alone.
    """

    where: str
    text: str

    @property
    def stamp(self) -> str:
        """The landing's UTC time as `YYYYMMDD-HHMMSS`, "" for a log that holds none.

        It is the start time in the log's name, else the time of the log's first timed line.
        """
        named = _STAMP.search(self.where)
        if named:
            return named.group(1)
        timed = _TIMED_LINE.search(self.text)
        if not timed:
            return ""
        return f"{''.join(timed.groups()[:3])}-{''.join(timed.groups()[3:])}"

    @property
    def verdict(self) -> str:
        """The landing's verdict token, "" for a log that holds none."""
        fields = detach.result_fields(self.text) or {}
        return fields.get("verdict") or last_verdict(self.text)[0]

    @property
    def line(self) -> str:
        """The landing's `VERDICT:` line, or one built from the token when it printed none."""
        return last_verdict(self.text)[1] or f"VERDICT: {self.verdict}"


@dataclass(frozen=True)
class Resumable:
    """A finished batch that passed every check, and what its resumed unit is told.

    Attributes:
        batch: the batch's manifest entry, a last resume that ran nothing not counted.
        pr: its open PR's URL.
        line: the `VERDICT:` line of the landing that ended `merge-conflict` or `pr-ci-red`.
        landed: that landing's `LandingLog.stamp`, "" when its log holds no time.
    """

    batch: Batch
    pr: str
    line: str
    landed: str

    @property
    def request(self) -> str:
        """The text `resume_batch` writes for the unit: the PR and the landing that stopped."""
        return json.dumps({"pr": self.pr, "line": self.line, "landed": self.landed})


def read_command(b: Batch) -> str:
    """One call on the batch's host: unit state, worktree, own landing log, conflicting files."""
    git = f"git -C {b.worktree}"
    logs = detach.batch_log_path(b.worktree, b.user)
    return (
        f"{unit_props_command(b)}; "
        f"echo '--- tree'; test -d {b.worktree}/.fanout && echo standing; "
        f"echo '--- idle'; "
        f"grep -s '\"{RAN_NOTHING}\": true' {b.worktree}/.fanout/report.json; "
        f"echo '--- landing'; "
        f"log=$({detach.trusted_dir_test(logs)} && "
        f"ls {logs}/land*-*.log 2>/dev/null | tail -n 1); "
        '[ -n "$log" ] && { echo "$log"; '
        "grep -hE '^(VERDICT:|LAND-RESULT:)' \"$log\"; }; "
        f"echo '--- conflicts'; {git} fetch --quiet origin {SERVER_TARGET.base_branch}; "
        f"{git} merge-tree --write-tree --name-only --no-messages "
        f'{SERVER_TARGET.base} HEAD; echo "exit=$?"'
    )


def _sections(stdout: str) -> tuple[str, dict[str, str]]:
    parts = _SECTION.split(stdout)
    return parts[0], dict(zip(parts[1::2], parts[2::2], strict=True))


def conflicting(section: str) -> list[str]:
    """The conflicting files in `read_command`'s `conflicts` section; [] for a clean merge."""
    lines = section.strip().splitlines()
    if not lines or lines[-1] != "exit=1":
        return []
    return [line for line in lines[1:-1] if line]


def local_logs(pr: str, dirs: Sequence[Path]) -> list[LandingLog]:
    """Every landing log of PR number `pr` under `dirs` on this host."""
    found = []
    for directory in dirs:
        for path in sorted(directory.glob(f"land{pr}-*.log")):
            try:
                found.append(LandingLog(str(path), path.read_text(errors="replace")))
            except OSError:
                continue
    return found


def log_dirs() -> list[Path]:
    """Where a landing run outside the batch's unit writes its log on this host."""
    return [detach.default_log_dir()]


def lander_logs(tools: Tools, b: Batch, pr: str) -> list[LandingLog]:
    """The verdict lines of each landing of PR number `pr` that `reland_command` started for `b`.

    [] for a batch of the user that runs this command, whose landings `log_dirs` holds, and
    when the landing host cannot be read.
    """
    if not b.user:
        return []
    login = b.account.login(LANDING_HOST)
    logs = detach.user_log_dir(b.user)
    command = (
        f"{detach.owned_dir_test(logs)} && "
        f"grep -HsE '^(VERDICT:|LAND-RESULT:)' {logs}/land{pr}-*.log"
    )
    try:
        proc = tools.run(login, command, READ_TIMEOUT_S, None)
    except subprocess.TimeoutExpired:
        return []
    lines: dict[str, list[str]] = {}
    for row in proc.stdout.splitlines():
        path, _, line = row.partition(":")
        lines.setdefault(path, []).append(line)
    return [
        LandingLog(f"{login}:{path}", "\n".join(said)) for path, said in lines.items()
    ]


def live_landing(tools: Tools, pr: str) -> str:
    """Who holds PR number `pr`'s landing lock and how to wait on it, or "" when nobody does.

    "" too when the locks' host cannot be read: the lock refuses no landing either then.
    It reads /proc/locks and never takes the lock, so it cannot fail a landing's own attempt.
    """
    path = lock_files.LOCK_DIR / lock_files.lock_name(pr)
    command = f"{lock_files.probe_command(str(path))}; cat {path} 2>/dev/null"
    try:
        proc = tools.run(LANDING_HOST, command, LOCK_TIMEOUT_S, None)
    except subprocess.TimeoutExpired:
        return ""
    state, _, record = proc.stdout.partition("\n")
    if state.strip() != "held":
        return ""
    try:
        holder = json.loads(record)
    except ValueError:
        holder = {}
    holder = holder if isinstance(holder, dict) else {}
    log = str(holder.get("log") or "")
    who = f"host {holder.get('host') or '?'}, pid {holder.get('pid') or '?'}"
    wait = f"cc-wait land {pr}" + (f" --log {log}" if log else "")
    return f"a landing of #{pr} is live ({who}); wait with `{wait}`"


def _next_step(run_id: str, verdict: str) -> str:
    if verdict in FINISHED_VERDICTS:
        return f"it merged, so run `fanout.py place clean {run_id}`"
    return (
        f"`fanout.py place status {run_id}` names its next step; pass --log <path> when a "
        "later landing wrote its log somewhere else"
    )


def resumable(
    run_id: str,
    b: Batch,
    tools: Tools,
    log: Path | None = None,
    dirs: Sequence[Path] | None = None,
) -> Resumable | str:
    """`b` ready to resume, or the reason it is not with the command that fits instead.

    Args:
        run_id: the run `b` belongs to, for the commands a refusal names.
        b: the batch's manifest entry.
        tools: the process boundary.
        log: the landing's log, when it is in none of the places this module looks.
        dirs: where landings run outside the unit write on this host; `log_dirs()` by
            default. A test passes its own.
    """
    name = f"{b.batch} on {b.login}"
    relaunch = (
        f"`fanout.py place launch --batch {','.join(str(n) for n in b.issues)}`, which "
        f"finishes the open PR on {b.branch} when one is left"
    )
    if b.removed_at:
        return (
            f"{name} was cleaned ({b.removed_at}), so no worktree or session is left to "
            f"resume; relaunch its issues with {relaunch}"
        )
    if b.repo != SERVER:
        return (
            f"{name} works {b.repo}, which lands through its own tooling and has no "
            "land.sh verdict to resume on; bring its branch up to date with that repo's tools"
        )
    try:
        proc = tools.run(b.login, read_command(b), READ_TIMEOUT_S, None)
    except subprocess.TimeoutExpired:
        return f"{name}: the read of its host timed out; run the same command again"
    head, sections = _sections(proc.stdout)
    active = _ACTIVE.search(head)
    if not active:
        return (
            f"{name}: its unit's state could not be read ({proc.stderr.strip()[-200:]}); "
            "run the same command again"
        )
    if active.group(1) in _LIVE:
        return (
            f"{name} is still running, and its own pipeline resumes a conflict it meets; "
            f"wait with `cc-wait fanout {run_id}`"
        )
    if "standing" not in sections.get("tree", ""):
        return (
            f"{name}: its worktree {b.worktree} is gone, and the session to resume went "
            f"with it; record that with `fanout.py place clean {run_id}`, then relaunch "
            f"its issues with {relaunch}"
        )
    held = tools.branch_prs(b.branch, b.repo)
    if held is None:
        return f"{name}: the PRs of {b.branch} could not be read; run the same command again"
    if not held.open:
        if held.merged:
            return (
                f"{name}: {held.merged[0]} merged; run `fanout.py place clean {run_id}`"
            )
        return (
            f"{name}: {b.branch} has no open PR, so nothing is left to land; discard the "
            f"batch with `fanout.py place abandon {run_id} {b.batch}`"
        )
    url = held.open[0]
    pr = url.rstrip("/").rsplit("/", 1)[-1]
    live = live_landing(tools, pr)
    if live:
        return f"{name}: {live}, then run this again"
    try:
        dirs = log_dirs() if dirs is None else dirs
    except detach.UntrustedLogDir as refused:
        return f"{name}: {refused}"
    if log is not None:
        try:
            logs = [LandingLog(str(log), log.read_text(errors="replace"))]
        except OSError as exc:
            return f"{name}: --log {log} could not be read ({exc.strerror})"
    else:
        logs = local_logs(pr, dirs)
        own = sections.get("landing", "").strip()
        if own:
            path, _, text = own.partition("\n")
            logs.append(LandingLog(f"{b.login}:{path}", text))
        logs += lander_logs(tools, b, pr)
    files = conflicting(sections.get("conflicts", ""))
    if not logs:
        return (
            f"{name}: found no landing log for #{pr}, in "
            f"{b.login}:{detach.batch_log_path(b.worktree, b.user)} "
            f"or under {', '.join(str(d) for d in dirs)}; "
            "name the log with --log <path>, or land the PR with "
            f"`{reland_command(pr, b.account)}` "
            "once a person has cleared any hold in the batch's last report"
        )
    last = max(logs, key=lambda entry: entry.stamp)
    if last.verdict not in RESUMED_VERDICTS:
        return (
            f"{name}: the newest landing of #{pr} ({last.where}) ended "
            f"`{last.verdict or 'with no verdict yet'}`, not `{MERGE_CONFLICT}` or "
            f"`{PR_CI_RED}`; {_next_step(run_id, last.verdict)}"
        )
    # A unit killed before it reports leaves the last run's report in place.
    if "Result=success" in head.splitlines() and sections.get("idle", "").strip():
        b = b.last_resume_uncounted()
    if b.conflict_resumes >= MAX_RESUMES:
        if files:
            left = f"#{pr} still conflicts with {SERVER_TARGET.base} in: {', '.join(files)}"
        else:
            left = f"#{pr}'s last landing ended: {last.line}"
        return (
            f"{name} was resumed {b.conflict_resumes} times, which is the limit; {left}. "
            f"Repair it by hand, or discard the batch with "
            f"`fanout.py place abandon {run_id} {b.batch}`"
        )
    return Resumable(b, url, last.line, last.stamp)


def resume_command(b: Batch, rung: sizing.Rung = sizing.DEFAULT) -> str:
    """The one call that restarts `b`, a finished batch of this repo, for a merge conflict.

    It clears a failed unit of the same name, replaces the batch's snapshot with master's
    `RESUME_SNAPSHOT_PATHS`, writes its own stdin to `launch.RESUME_REQUEST`, and starts the unit
    `launch.launch` would with `launch.RESUME_FLAG`. It makes no worktree and removes none.
    """
    target = server_target(b.account)
    wt = worktree_path(b.batch, target)
    return " && ".join(
        [
            f"{{ systemctl --user reset-failed {b.unit} 2>/dev/null; "
            f"rm -rf {snapshot_root(b.batch, target)}; }}",
            launch_mod.snapshot_command(b.batch, target, RESUME_SNAPSHOT_PATHS),
            launch_mod._step(
                f"cat > {wt}/{launch_mod.RESUME_REQUEST}", "request write"
            ),
            launch_mod.systemd_run_command(b.batch, target, rung=rung, resume=True),
        ]
    )


def resume_batch(tools: Tools, b: Batch, request: str, rung: sizing.Rung) -> None:
    """Start the unit that resumes finished batch `b`, feeding `request` to `launch.RESUME_REQUEST`.

    The caller holds the launch lock and has passed the gates `launch`'s caller passes.

    Raises:
        launch.LaunchError: the call failed or timed out. The worktree and its branch are left as
            they were, whichever step failed.
    """
    proc = launch_mod._run(tools, b.login, resume_command(b, rung), request, "resume")
    if proc.returncode != 0:
        step = launch_mod._attribute_failure(proc.stderr) or "resume command"
        raise launch_mod.LaunchError(
            f"{step} failed ({proc.returncode}): {proc.stderr.strip()}"
        )


def add_resume_arguments(parser: argparse.ArgumentParser) -> None:
    """Add what `place resume` takes after its run id."""
    parser.description = (
        "Restart a finished batch's implementer to bring its PR's branch up to master "
        "after a landing ended merge-conflict, or to fix the failed checks after a landing "
        "ended pr-ci-red; then review what it pushed, and land again. "
        "The pipeline lands the PR as it would have at first; a PR it does not land ends "
        "reviewed, with the land.sh command in its report."
    )
    parser.add_argument("batch")
    parser.add_argument(
        "--log",
        type=Path,
        help="the log of the landing that ended merge-conflict or pr-ci-red, when it is "
        "neither in the "
        "batch's worktree nor where this session's `land.sh --detach` writes",
    )
    # Seams for the tests: where a session's landings write, and the lock wait.
    parser.add_argument("--log-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--lock-wait", type=float, default=launch_lock.WAIT_S, help=argparse.SUPPRESS
    )


def cmd_resume(
    args: argparse.Namespace,
    tools: Tools,
    readings: Callable,
    placement: Callable,
) -> int:
    """Restart one finished batch for its PR's merge conflict with master.

    `readings` and `placement` are `place.candidate_readings` and `place.placement`, the
    gates a launch passes, handed in because `place` imports this module.

    It holds the launch lock from its first manifest read to its manifest save, as `launch`
    does, so the live-batch cap counts this unit against a launch that runs beside it.
    """
    wait_s = args.lock_wait
    try:
        with launch_lock.held(args.manifest_root, lambda: args.run_id, wait_s):
            return _resume_locked(args, tools, readings, placement)
    except launch_lock.LockTimeout as exc:
        error(
            f"{exc} after a {wait_s:g} s wait — nothing was read or started; "
            "run the same resume again once that launch has ended"
        )
        return FANOUT_PLACE_LOCK_TIMEOUT


def _resume_locked(
    args: argparse.Namespace,
    tools: Tools,
    readings: Callable,
    placement: Callable,
) -> int:
    """Check, gate and start the resume; the caller holds the launch lock."""
    root = args.manifest_root
    run = manifest_mod.load(args.run_id, root=root)
    index = next(i for i, b in enumerate(run.batches) if b.batch == args.batch)
    b = run.batches[index]
    dirs = [args.log_dir] if args.log_dir else None
    found = resumable(run.run_id, b, tools, args.log, dirs)
    if isinstance(found, str):
        error(found)
        return FANOUT_PLACE_FAILED
    registered = registered_keys(tools)
    if isinstance(registered, str):
        error(f"{registered} — refusing to resume")
        return FANOUT_PLACE_NO_SIGNING_HOST
    good = readings(tools, registered, [b.host], root)
    if isinstance(good, int):
        return good
    placed = placement([b.batch], good, b.host, root, lambda *_: b.user)
    if placed is None:
        return FANOUT_PLACE_NOTHING_PLACED
    try:
        resume_batch(tools, b, found.request, sizing.by_name(b.rung))
    except launch_mod.LaunchError as exc:
        error(" ".join(f"{b.batch} on {b.login}: {exc}".split()))
        return FANOUT_PLACE_FAILED
    resumed = found.batch.resumed_for_conflict()
    run.batches[index] = resumed
    manifest_mod.save(run, root=root)
    print(
        f"run {run.run_id}: resumed {b.batch} on {b.login} for {found.pr} "
        f"(resume {resumed.conflict_resumes} of {MAX_RESUMES}); "
        f"wait with cc-wait fanout {run.run_id}"
    )
    return FANOUT_PLACE_OK
