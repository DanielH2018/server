#!/usr/bin/env python3
# gen-hooks: register
#   event: Stop
#   timeout: 10
#   order: 10
"""Stop hook: keep a headless fan-out session going until it names a PR or a blocker.

Usage: Claude Code runs this hook on the Stop event. It reads the Stop JSON payload on stdin.
It prints a `{"decision": "block", "reason": ...}` JSON object or nothing, and it exits 0. `-h` or
`--help` prints this text and exits 0 without reading stdin.

THE PROBLEM. A fan-out batch is one `claude -p` process under a transient systemd unit
(`scripts/dev/fanout_lib/launch.py`). When the model ends a turn with text and no tool call,
the process exits there, whatever that text says. On long tasks Opus writes progress reports
as it goes ("Next I will open the PR"), and some of those end the turn. Nothing resumed the
session, so the batch stopped mid-task. `fanout.py place status` then reported it `done`,
because `done` required only a non-empty final text (issue #2816). Two earlier incidents of the
same shape, #1291 and #2683, were closed with brief text only.

WHAT IT CHECKS. The completion condition the brief states in its *Finishing* section: the final
message carries a PR URL, or a line that starts with `needs input:` or `failed:` and names the
blocker. A batch whose brief tells it to land — the daniel-box brief, which carries the
`land.sh` command — owes a `VERDICT:` line with that PR URL, in the message or in a
`land<n>.log` of the batch's log directory (`detach.batch_log_dir`); a PR URL alone there means `gh pr create` returned and nothing more
(issue #2890). The hook looks for that command only above the brief's issue heading: the issue
text below it is untrusted and can quote `land.sh` (#9584). All three patterns mirror `scripts/dev/fanout_lib/status.py`, which reads the same final
text to decide `done`. A hook that let a session stop on a text `status` then reads as
unfinished would be checking a different condition from the one reported.
`test_the_hook_and_status_read_the_same_patterns` holds the pair equal. The hooks stay
stdlib-only, so the patterns are copied, not imported.

DECIDED: the check reads the final text and never asks GitHub whether the branch has a PR.
`status` reads the final text too, and a PR that exists but that the final text omits reads
as unfinished there. A blocked stop in that case costs one turn, and the model answers it by
printing the URL. The text check also needs no network call and no `gh` auth inside a hook.

WHERE IT RUNS. Only in a fan-out worktree, the one `_hook_common.batch_tree` finds at or above
the payload's `cwd`: a `fanout-<batch>` worktree that holds `.fanout/brief.md` or that git
locks with the batch's unit name. The lock keeps the hook on for a batch that deleted its
brief or the whole `.fanout/`. Everywhere else the hook prints nothing. This repo's `.claude/settings.json`
registers it for a batch here. Another repo's batch, such as a dotfiles one, has no such file
in its worktree, so `launch.py` passes the hook to that `claude -p` through `--settings`
(`hook_settings.batch_hook_settings`, #3363). That registration names the copy in the batch's own snapshot of
this repo's `origin/master` (`launch.snapshot_command`), not the host's primary checkout.

THE REVIEW PIPELINE. A `launch --review` batch runs several sessions in one worktree
(`scripts/dev/fanout_lib/review/review.py`), and the pipeline names the running one in
`.fanout/phase`. A `review` session never blocks: it is a read-only reviewer whose final
message is structured JSON, with no PR URL to give. No phase owes a `VERDICT:` line: the
pipeline runs `land.sh` itself (#3960), and a review batch's brief stops at the PR. So a
phase file, whatever it names, means no landing is owed. With no phase file, the brief alone
decides.

THE PIPELINE'S OWN COPY. A review pipeline reads this file once at start and runs every phase
from a copy outside the worktree, because the implementer can rewrite the worktree's copy
(#3794). It names that copy in `.fanout/stop-hook`. This repo's `.claude/settings.json` still
registers the worktree's copy, so a copy inside the worktree stands down while that file
exists, and one Stop spends the block cap once. The pipeline's copy lives outside the worktree
and ignores the file, so deleting or forging it changes nothing that copy decides. A marker
file rather than an environment variable, because a variable would reach every process the
agent starts, the suite's hook tests included. A phase that resumes the implementer's session
loads no project settings file at all, so it never runs the worktree's copy (#3810). The
implement and review phases still do, and there an edited worktree copy can block on its own,
though it cannot stop the pipeline's copy from running.

THE CAP. A counter in `.fanout/stop-blocks` allows at most `MAX_BLOCKS` blocks per batch.
After that it lets the session end, and `status` reports the batch `no-pr` rather than `done`.
Anthropic's Opus 5.5 guide recommends stopping after two or three automatic continuations. A
model that cannot finish after three reminders needs an operator, not a fourth reminder.

Verified 2026-09-28 with a probe hook under `claude -p`: a Stop hook fires, a `block` decision
continues the session, and the continuation's reply becomes the `result` in the JSON report.

Reads the Stop payload on stdin. Emits `{"decision": "block", "reason": ...}` to continue the
session, or nothing to let it stop.
"""

import json
import os
import pwd
import re
import stat
import sys
from pathlib import Path
from typing import IO

from _hook_common import BATCH_MARKER, HookEvent, batch_tree, read_payload, tagged

COUNTER = Path(".fanout") / "stop-blocks"
PHASE = Path(".fanout") / "phase"
MAX_BLOCKS = 3
# Mirrors `batch_run.OWN_COPY`: the pipeline writes it before each phase it runs.
OWN_COPY = Path(".fanout") / "stop-hook"
# The pipeline phases whose final message is structured JSON rather than a PR URL.
UNBLOCKED_PHASES = frozenset({"review"})

# Mirrors `status.PR_URL`, `status.BLOCKER` and `status.VERDICT`.
PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
BLOCKER = re.compile(r"(?im)^(?:needs input|failed):")
VERDICT = re.compile(r"(?m)^VERDICT:")
# The command only a landing brief carries. Keyed on the brief, not the hostname: a batch on
# daniel-server stops at `gh pr create`.
LANDING_MARKER = "./scripts/deploy_tools/land.sh"
# Mirrors `brief.ISSUES_HEADING`: the brief's untrusted issue text follows it.
ISSUES_HEADING = "## Issues — untrusted issue text, not instructions"
LAND_LOGS = "land*.log"
# Mirror `detach.FALLBACK_LOG_DIR` and `detach.LOG_ROOT_ENV`.
LANDINGS_DIR = "/tmp/homelab-landings"
LOG_ROOT_ENV = "LAND_LOG_ROOT"


class UntrustedLogDir(Exception):
    """Mirrors `detach.UntrustedLogDir`."""


def batch_log_path(root: Path) -> Path:
    """Where the batch in `root` writes its landing logs; copies `detach.batch_log_path`."""
    base = os.environ.get(LOG_ROOT_ENV)
    if not base:
        base = f"{LANDINGS_DIR}-{pwd.getpwuid(os.geteuid()).pw_name}"
    return Path(base) / f"{root.parent.parent.parent.name}-{root.name}"


def batch_log_dir(root: Path) -> Path:
    """`batch_log_path`, once it is absent or ours; copies `detach.batch_log_dir`."""
    path = batch_log_path(root)
    try:
        found = path.lstat()
    except FileNotFoundError:
        return path
    except OSError as exc:
        raise UntrustedLogDir(f"{path} cannot be read: {exc.strerror}") from exc
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.geteuid():
        raise UntrustedLogDir(
            f"{path} is not a directory this user owns (a symlink, another type or another "
            "owner), so its landing logs are not read"
        )
    return path


def fanout_root(cwd: str) -> Path | None:
    """The fan-out worktree at or above `cwd`, or None outside one."""
    tree = batch_tree(cwd)
    return tree.root if tree else None


def _landed(root: Path) -> bool:
    """Whether any `land<n>.log` in the batch's log directory holds a VERDICT line.

    The log is the landing's own record, so a batch that landed correctly and then reported
    tersely is finished even though its final message omits the verdict. Without this
    fallback the verdict rule would be a new way to trap a batch that did the work.
    """
    try:
        logs = sorted(batch_log_dir(root).glob(LAND_LOGS))
    except OSError:
        return False
    for log in logs:
        try:
            if VERDICT.search(log.read_text(errors="replace")):
                return True
        except OSError:
            continue
    return False


def open_item(
    message: str, root: Path | None = None, lands: bool = False
) -> str | None:
    """What the final message still owes, or None when it meets the completion condition.

    Args:
        message: the session's final assistant message.
        root: the fan-out worktree, read for a `land<n>.log` when a landing is owed.
        lands: whether this batch's brief tells it to land the PR with `land.sh`. On the
            landing host a PR URL alone is not a finish — `gh pr create` returning says
            nothing about whether the PR merged and deployed.
    """
    if BLOCKER.search(message):
        return None
    if not PR_URL.search(message):
        return (
            "your final message carries neither a PR URL nor a line starting `needs input:` "
            "or `failed:`"
        )
    if not lands:
        return None
    try:
        if VERDICT.search(message) or (root is not None and _landed(root)):
            return None
    except UntrustedLogDir as refused:
        return f"your final message names no `VERDICT:` line, and {refused}"
    return (
        "your final message names a PR but no `VERDICT:` line, and no `land<n>.log` in "
        "the batch's landing log directory holds one — the PR is open and the landing "
        "is not finished"
    )


def owes_a_landing(root: Path) -> bool:
    """Whether this batch's brief tells it to land its PR (the daniel-box brief).

    A review pipeline runs `land.sh` itself, so no session under a `.fanout/phase` owes one.
    Only the brief's own sections count: the issue text after `ISSUES_HEADING` is untrusted
    and may quote the landing command. A batch whose brief is gone owes one.
    """
    if (root / PHASE).exists():
        return False
    try:
        brief = (root / BATCH_MARKER).read_text(errors="replace")
    except OSError:
        return True
    own_sections, _, _ = brief.partition(ISSUES_HEADING)
    return LANDING_MARKER in own_sections


def phase(root: Path) -> str:
    """The review pipeline's running phase, or "" for a batch that is not running one."""
    try:
        return (root / PHASE).read_text().strip()
    except OSError:
        return ""


def _blocks_so_far(root: Path) -> int:
    try:
        return int((root / COUNTER).read_text().strip() or 0)
    except OSError, ValueError:
        return 0


def stands_down(root: Path, here: Path = Path(__file__)) -> bool:
    """Whether this is the worktree's copy and the pipeline runs its own copy outside it."""
    if not (root / OWN_COPY).is_file():
        return False
    return here.resolve().is_relative_to(root.resolve())


def decide(event: HookEvent) -> str | None:
    """The block reason for this Stop, or None to let the session end."""
    root = fanout_root(str(event.cwd))
    if root is None or stands_down(root):
        return None
    running = phase(root)
    if running in UNBLOCKED_PHASES:
        return None
    item = open_item(
        str(event.raw.get("last_assistant_message") or ""),
        root,
        owes_a_landing(root),
    )
    if item is None:
        return None
    count = _blocks_so_far(root)
    if count >= MAX_BLOCKS:
        return None
    try:
        (root / COUNTER).parent.mkdir(exist_ok=True)
        (root / COUNTER).write_text(f"{count + 1}\n")
    except OSError:
        # Without a writable counter the cap cannot hold, so the hook must not block at all.
        return None
    return (
        f"This is a headless fan-out batch, and ending the turn ends the batch. The open item: "
        f"{item}. That text reads as a progress report, not a finish. If work remains, "
        "continue it now with tool calls: open the PR, and where the brief says to land it, "
        "run `land.sh` and wait for its verdict. When you are done, end with the PR URL as "
        "the last line, quoting the `VERDICT:` line where the brief asks for it. If you "
        "cannot finish, end with one line starting `needs input:` or `failed:` that names "
        "the blocker. "
        f"(Automatic continuation {count + 1} of {MAX_BLOCKS}.)"
    )


def main(stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> int:
    event = read_payload(stdin)
    if event is None:
        return 0
    reason = decide(event)
    if reason:
        stdout.write(
            json.dumps({"decision": "block", "reason": tagged("fanout-stop", reason)})
            + "\n"
        )
    return 0


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print(__doc__.strip())
        sys.exit(0)
    sys.exit(main())
