#!/usr/bin/env python3
"""File, re-observe, escalate and close Claude's unfixed findings as GitHub Issues.

WHY A WRAPPER. The homelab-review skill, the review-and-fix command and an ordinary session all produce findings
nobody fixes that day. GitHub Issues has the status field; this script owns the three rules that make issues a
register rather than a pile: one issue per fingerprint, a re-observation is a comment and the third one
escalates, and a refuted finding stays closed.

Every command PLANS a list of gh argv first (pure, unit-tested), then runs it. `--dry-run`
prints the plan and writes nothing.

VERIFY-BY. `open --verify-by '<how to check it>'` stores prose in the issue body under a `## Verify-by` heading;
`verify` prints those descriptions back so a person or an agent can act on them. NOTHING IS EXECUTED. Prose
describes any check, including the ones no safe command can express, and it removes the need to execute text read
out of a GitHub issue body. A verify-by written before that change is still read back correctly: the fence around
it is stripped and the command shown as the instruction it always was.

This file is `main` and the exit contract: the `--repo` checkout refusal, the gh error handling
and the board sync after a write. Each subcommand's parser and handler sit together in a
`findings_lib/*_cli.py` module, and `findings_lib/command_table.py:SUBCOMMANDS` lists them once,
for both the parser and the dispatch. The vocabulary and the pure reads are
`findings_lib/issue_model.py`, the gh argv are `findings_lib/plans.py`, the gh calls are
`findings_lib/gh_calls.py`, claim staleness is `findings_lib/claim.py`, and verify-by is
`findings_lib/verify.py`.

Usage (every subcommand also takes `--repo OWNER/NAME`; see below)::

    uv run python scripts/dev/findings.py sync-labels
    uv run python scripts/dev/findings.py open --title "..." --body-file f.md \\
        --severity high --kind gap [--domain network] [--file path/to/file.py:12] \\
        [--source review-2026-09-02] [--no-vetted-remediation] \\
        [--verify-by 'Run probe.py health <svc>; it should exit 0.'] \\
        [--not-before 2026-09-12] [--reserve] [--repo DanielH2018/dotfiles] [--dry-run]
    uv run python scripts/dev/findings.py touch 688 [--source review-2026-09-02] \\
        [--body-file detail.md]
    uv run python scripts/dev/findings.py comment 688 --body-file note.md
    uv run python scripts/dev/findings.py defer 688 --until 2026-09-12
    uv run python scripts/dev/findings.py defer 688 --clear
    uv run python scripts/dev/findings.py assist 688 --ask 'Keep lynis? yes or no'
    uv run python scripts/dev/findings.py assist 688 --done 'remove it'
    uv run python scripts/dev/findings.py reserve 688 [--clear]
    uv run python scripts/dev/findings.py remedy 688 --body-file remedy.md
    uv run python scripts/dev/findings.py claim 688 701 --worktree worktree-foo \\
        [--session id] [--force]
    uv run python scripts/dev/findings.py release 688 --worktree worktree-foo [--reason "..."]
    uv run python scripts/dev/findings.py claims [--worktree <branch>] [--all] [--json]
    uv run python scripts/dev/findings.py reap [--dry-run]
    uv run python scripts/dev/findings.py close 688 --fixed [--pr 700]
    uv run python scripts/dev/findings.py close 688 --refuted --reason "..."
    uv run python scripts/dev/findings.py close 688 --accepted --reason "..."
    uv run python scripts/dev/findings.py list [--severity S] [--domain D] [--milestone "<title>"|none] [--limit N] [--json]
    uv run python scripts/dev/findings.py history <terms> [--file path] [--limit N] [--json]
    uv run python scripts/dev/findings.py show 688 [--full] [--json]
    uv run python scripts/dev/findings.py export --out register.json
    uv run python scripts/dev/findings.py verify --all
    uv run python scripts/dev/findings.py verify 688 701
    uv run python scripts/dev/findings.py next [--milestone "<title>"|none] [--limit N] [--waiting] [--json]
    uv run python scripts/dev/findings.py new-issues [--after N] [--milestone none] [--describe]
    uv run python scripts/dev/findings.py new-issues --milestone "<title>" [--describe]
    uv run python scripts/dev/findings.py sync-board [688 701] [--dry-run]

THE PROJECT BOARD FOLLOWS THE ISSUE. After any subcommand that writes or comments on an
issue, `main` makes that issue's item on the "Server Issue Tracking" Project agree with it:
Status (Todo, In Progress while a worktree holds its claim or an open PR will close it, Done
once closed). `findings_lib/board.py` owns the mapping. A board
write that fails prints one warning and leaves the exit code alone, because nothing reads the
board back; `sync-board` repairs it, and with no numbers it checks every open issue. Another
repo's register has no board, so `--repo` other than this one skips it.

WORKING ANOTHER REPO'S REGISTER. Every subcommand takes `--repo OWNER/NAME` and then works
that repo's own `claude` register, with the same labels, trailer, fingerprint dedup and claim
protocol it has here. Every gh call carries the flag, reads included: a dedup read against
this repo while the create went elsewhere would re-file the finding on every run, and issue
numbers collide across repos, so `next` reading this repo's PRs would withhold dotfiles #12
for a server PR that closes #12. `claim`, `claims`, `reap` and `next` also judge each claim
against that repo's local checkout and its default branch (`REGISTER_CHECKOUTS` in
`fanout_lib/target.py`), because a claim names a branch in the repo that owns the issue.
They refuse a repo that table does not list, with exit 2. `issue-fanout` has the dotfiles
route end to end.

CLOSING A FINDING. `--fixed` closes as completed. The other two close as not planned and are
terminal, so `open` refuses to re-file the same fingerprint afterwards: `--refuted` records
that a skeptic disproved it, and `--accepted` records that it is TRUE and the operator chose
to live with the trade-off. Both need `--reason`. Reach for `--accepted` rather than closing
by hand — a hand-close is invisible to the dedup, so the next review re-files an accepted
decision and the comment on it reads "treat as a regression".

RELEASING A STRANDED CLAIM. Every path that ends or restarts an issue's life releases the claim on it first,
whoever holds it — `close` and `open`'s reopen path alike, both through `plan_release_held`. `claims`, `reap` and
`next` read OPEN issues, so a claim left on a closed one is invisible to every view at once rather than merely
wrong, and a reopen brings it back LIVE.

CLAIMING AN ISSUE. `claim` posts a `Claim:` comment, which moves the issue's board Status to
In Progress, so a worktree fanning out several issues at once knows which are its own;
`release` reverses that. A claim only counts from the operator's own comment — this repo is public, so any
account can post a `Claim:` or `Released:` trailer and none of them decide anything. `claim`
refuses an issue another worktree LIVE-holds, refuses issues an operator holds, closed issues and
issues outside the `claude` register, RELEASES a claim it finds stale and takes the issue,
and treats re-claiming its own claim as a no-op; `release` refuses any claim but its own.
Before it writes
anything, `claim` checks that `--worktree` would not read STALE the moment the claim lands,
and refuses with `--force` named unless it is passed. `claims` lists every claim, warning on
stderr (but still rendering) if the worktree read failed; `reap` refuses outright on that
same failure, and `claim` leaves a stale claim standing rather than reaping on a guess.
`claim` takes every issue it can and refuses the rest, so one held issue does not cost
the good claims in the same batch.

SESSION MILESTONES. `milestone start "<title>" --worktree <branch>` opens a GitHub milestone
for one piece of focused work, and no other command makes a branch one. While it is open, `claim` files
the branch's issues under it and `release`, `reap`, `assist` and `reserve` take them back out. `close`
leaves a fixed issue in. The `session-milestone` workflow files the branch's PR and closes
the milestone once nothing in it is open. A later claim or PR reopens it. `milestone status`
shows it, and `milestone close` abandons it. `findings_lib/milestone.py` has the rest.

PROJECT MILESTONES. `milestone start --project "<title>" --worktree <branch>` opens a session
milestone that also holds a backlog. `milestone add <n...>` files unclaimed issues under it
and `milestone remove <n...>` takes them out. `release`, `reap`, `assist` and `reserve` leave an issue
in a project. `next`, `list` and `new-issues` take `--milestone "<title>"` for the issues
one milestone holds, and `--milestone none` for the issues no open milestone holds. An open
project RESERVES its backlog for its branch: `next` offers a backlog issue only under
`--milestone "<title>"` and counts the rest on a `reserved by a project` line, `list` marks
each `[project:<title>]`, and `claim` refuses another branch, naming the project.
`milestone remove <n> --worktree <its branch>` takes an issue out of the backlog. A closed
project and a session milestone reserve nothing.

GROUPS. `milestone group "<title>" <n...>` makes a milestone no branch owns and files the
issues in it, so a backlog can be prepared before a session runs it. A group reserves
nothing and nothing closes it on its own. A group's issues leave `next --milestone none`;
`next --milestone "<title>"` lists them. `status`, `close`, `add` and `remove` name it with
`--group "<title>"` in place of `--worktree`. `milestone start --project "<title>"
--worktree <branch>` ADOPTS a group of that title: it becomes the branch's project, backlog
included. The same command adopts a project whose owner branch no worktree on either host
holds, and refuses one whose owner is live, naming the owner. `milestone disown --worktree
<branch>` is the way back: it returns the branch's open project to a group without closing
it. A milestone with a description of its own is never adopted.

PICKING UP WORK. `next` prints EVERY issue a session may claim, best severity first,
withholding issues an operator holds, issues deferred to a later date, issues an open issue blocks, issues a LIVE claim already
holds, issues an open PR already says it closes, and issues in an open project other than the `--milestone` it reads. An issue whose claim is stale IS
offered, marked with who holds it — `claim` reaps that claim on the way past, and `reap`
clears every one of them at once. `--limit N` bounds the list; there is no default bound,
because one truncated the free set silently and the reader took ten rows for all of them.

SEVERITY, DOMAIN AND DATES ARE ISSUE FIELDS. `open --severity` sets the issue's Severity
issue field, `open --domain` its Domain field and `open --not-before` its Not Before field,
once the issue exists, because `gh issue create` cannot set one; re-running the same `open`
repairs a failed write. Every loader in
`findings_lib/gh_calls.py` reads them with `attach_fields`, and a failed read fails the
command rather than reading as "nothing is deferred". `open --kind` sets the issue type in
the same write: Gap, Improvement or Feature.

DEFERRING AN ISSUE. `defer <n> --until <date>` (or `open --not-before <date>`) sets the issue's Not Before
field. `next` and `claim` withhold it while today is before that date and offer it ON the date, with
nothing to clear: the date expires by comparison, which an operator hold cannot. `next` still names a deferred issue —
under a `deferred:` line, and on stderr under `--json` so the array stays the free set — because a silently
withheld issue reads as a closed one to whoever looks at the backlog. `defer <n> --clear` lifts it early.

BLOCKING AN ISSUE ON OTHER WORK. `block <n> --on <m>` (or `open --blocked-by <m>`) records GitHub's native
"blocked by" relationship. `next` and `claim` withhold the issue while any blocker is open, and it frees itself the
moment the last one closes, so use it rather than a guessed date when the issue waits on another issue or on the
PR that closes one. A set of changes with no issue gets one filed first. `next` names a blocked issue under a
`blocked:` line, as it names a deferred one. A block and a date can both apply, as for work that waits on an
issue and then on a retention period, and `next` offers the issue only once both have passed.
`block <n> --clear` removes every blocker now, or only those `--on` names. When a body says the finding waits on
`#<m>` or a slice code ("once R4 retires", "after H7.53"), `open` and `defer` print a stderr hint naming the issue
and the `block` command; a slice resolves to the issue titled `<code>:`, and a closed one is called out instead.

HOLDING AN ISSUE FOR THE OPERATOR. Two labels hold an issue: `next` withholds it, `claim`
refuses it, and `list` marks it with the label. Unlike a date, a hold never expires.
- `operator-assist`: Claude does the work once the operator takes one step: runs a command,
  makes a check, or answers a yes/no or A/B question. `assist <n> --ask "<the step>"` sets it
  and posts the step as an `Operator ask:` comment; `next` counts held issues and
  `next --asks` lists each ask. Once the operator answers, `assist <n> --done "<answer,
  verbatim>"` posts the answer and lifts the label, and a session may run it.
- `operator-only`: the operator's own work or decision. `reserve <n>` (or `open --reserve`)
  sets it and only the operator lifts it, with `reserve <n> --clear`. `assist` refuses an
  `operator-only` issue in both directions.
Holding an issue also releases any claim on it, because `reap` skips held issues and would
never clear that claim. `open --reserve` labels an issue the dedup matched as well as a new
one, so the flag is never dropped silently.

RECORDING A RULED REMEDY. `open --no-vetted-remediation` labels a finding whose every proposed
fix failed review. Once the operator rules on a remedy, `remedy <n> --body-file f.md` posts it
as a `Vetted remedy:` comment, which a fan-out brief carries, and removes the label.

Exit codes: 0 done; 1 gh failed, or `reap` refused a git read failure rather than call it
"nothing is claimed"; 64 bad arguments, which includes a `--worktree` name the claim trailer
could not carry and a `--milestone` title no milestone has; 3 nothing was written because the issue refuses it — closed, held for the operator,
deferred to a later date, blocked by an open issue, outside the register, held by another worktree or milestone, reserved by another branch's open project, not claimed, or
lost a race to another claim — or because `claim`'s own `--worktree` would read stale at
birth, or because `assist` or `reserve` found the hold already in the state it was asked for or `operator-only`, or `remedy` found no
`no-vetted-remediation` label.
"""

import dataclasses
import subprocess
import sys

# DECIDED: the leaves are imported as `dev.findings_lib.<leaf>`, never as bare siblings.
# `scripts/docs/reference/backlog.py` reaches this code as `dev.findings` with only
# `scripts/` on sys.path, so a bare `from issue_model import ...` would raise
# ModuleNotFoundError under the docs-refresh cron while pytest stayed green.
from dev.findings_lib.board import board_warning
from lib.cli_help import refuse_help_under_describe
from lib.exit_codes import FINDINGS_BAD_ARGS
from lib.worktrees import held_by_readable_process
from dev.findings_lib.command_table import BY_NAME, build_parser
from dev.findings_lib.gh_calls import created_number
from dev.findings_lib.issue_model import PR_REPO
from dev.fanout_lib.target import REGISTER_CHECKOUTS
from dev.findings_lib.boundaries import FindingsTools, aimed, read_peer_worktrees


_ISSUE_WRITES = frozenset({"edit", "close", "reopen", "create", "comment"})


def _recording_writes(tools: FindingsTools) -> tuple[FindingsTools, dict[int, bool]]:
    """``tools`` whose `gh` notes each issue a successful write changed.

    The dict maps each written issue to whether the command left it closed, which the
    hourly board sweep of open issues never reads.
    """
    written: dict[int, bool] = {}
    inner = tools.gh

    def gh(*argv: str, **kwargs) -> subprocess.CompletedProcess[str]:
        result = inner(*argv, **kwargs)
        if len(argv) > 2 and argv[0] == "issue" and argv[1] in _ISSUE_WRITES:
            number = created_number(
                result.stdout if argv[1] == "create" else str(argv[2])
            )
            if number is not None:
                if argv[1] in ("close", "reopen"):
                    written[number] = argv[1] == "close"
                else:
                    written.setdefault(number, False)
        return result

    return dataclasses.replace(tools, gh=gh), written


# The subcommands whose verdict depends on which worktrees exist, so `--repo` needs a checkout.
_READS_WORKTREES = frozenset({"claim", "claims", "reap", "next", "new-issues"})


def main(argv: list[str] | None, tools: FindingsTools) -> int:
    """Entry point: parses argv and dispatches to the matching subcommand handler.

    Catches gh failures at this outer layer so every subcommand handler can call ``gh``
    directly without duplicating error handling.

    Args:
        argv: command-line arguments, or None to use ``sys.argv``.
        tools: the process boundaries. Required — the `__main__` block below is the only
            place that builds the real ones, so a caller that drops the argument gets a
            TypeError instead of silently reaching real `gh` and real subprocesses.

    Returns:
        The dispatched handler's exit code, or 1 if `gh` failed.
    """
    # The first non-blank line, not `[1]`: line 1 of the docstring is blank, so `[1]` gave argparse
    # an empty description.
    summary = next((line for line in (__doc__ or "").splitlines() if line.strip()), "")
    parser = build_parser(summary)
    refuse_help_under_describe(parser, argv)
    args = parser.parse_args(argv)
    if (
        args.repo is not None
        and args.cmd in _READS_WORKTREES
        and args.repo not in REGISTER_CHECKOUTS
    ):
        # Judged against this repo's worktrees, every claim on another repo's issue names a branch
        # nothing here has: `reap` would release them all and `claim` would refuse every one.
        sys.stderr.write(
            f"{args.cmd}: --repo {args.repo} has no local checkout to judge claims against; "
            f"known: {', '.join(sorted(REGISTER_CHECKOUTS))} "
            "(fanout_lib/target.py REGISTER_CHECKOUTS)\n"
        )
        return FINDINGS_BAD_ARGS
    tools = aimed(tools, args.repo)
    handler = BY_NAME[args.cmd].run
    if args.cmd != "sync-board" and args.repo in (None, PR_REPO):
        tools, written = _recording_writes(tools)
    else:
        written = {}
    try:
        return handler(args, tools)
    except (subprocess.SubprocessError, OSError) as exc:
        # OSError covers a missing `gh`; SubprocessError covers TimeoutExpired as well as
        # CalledProcessError.
        if isinstance(exc, subprocess.CalledProcessError):
            sys.stderr.write(
                f"gh failed ({exc.returncode}): {(exc.stderr or '').strip()}\n"
            )
        else:
            sys.stderr.write(f"gh failed: {exc}\n")
        return 1
    finally:
        if written:
            closed = {n for n, is_closed in written.items() if is_closed}
            warning = board_warning(
                tools.sync_board(sorted(written), tools.repo), closed
            )
            if warning:
                sys.stderr.write(warning + "\n")


if __name__ == "__main__":
    # The one site that builds the real boundaries: `main` requires them so a caller that forgets
    # `tools` fails with a TypeError rather than reaching real `gh`. `gh_calls.load_issues` keeps
    # its own default for `scripts/docs/reference/backlog.py`.
    raise SystemExit(
        main(
            None,
            FindingsTools(
                peer_worktrees=read_peer_worktrees,
                tree_held=held_by_readable_process,
            ),
        )
    )
