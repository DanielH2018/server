# Claiming Issues and Fan-Out

Several Claude sessions work this repo at once. The backlog is a set of GitHub Issues that
`scripts/dev/findings.py` manages. A session claims an issue before it works it, the operator can
hold an issue for themselves, and the `/issue-fanout` skill sends agents at a batch of issues.
This page says how the claims, the holds, the fan-out and the coordinator sessions work.

As the operator, you act on an issue in these ways:

- Keep it for yourself with `reserve <n>`, and give it back with `reserve <n> --clear`.
- Answer an `Operator ask:` on an `operator-assist` issue. `next --asks` lists them.
- Hold it until a date with `defer`, or until another issue closes with `block <n> --on <m>`.
- See who works it in the Status column of the "Server Issue Tracking" Project.

## Why the claim is not an assignee

`gh` authenticates as a single account. Assigning an issue would name the operator, not the
session, so every claim would be indistinguishable from every other. The claim has to carry a
session-level identity itself.

## Vocabulary

`LABELS` in `findings_lib/issue_model.py` holds every label that `sync-labels` creates. A claim
carries no label: the Claim comment is the record, and the Project board's Status shows it (see
*The Project board follows the issue*).

Two labels hold an issue for the operator, and `next` withholds and `claim` refuses both.

- `operator-assist`: Claude does the work once the operator takes one named step, such as a
  privileged command, a physical or UI check, or a one-word ruling. `findings.py assist <n>
  --ask "<the step>"` posts the step as an `Operator ask:` comment, and `next --asks` lists
  each one, so a coordinator hands the operator ready-to-run commands and one-word
  questions. The hold means the issue waits on that step. Once the operator answers, any session
  may run `assist <n> --done "<the answer, verbatim>"`, which posts the answer and lifts the
  label. A batch brief carries both comments, so the answer reaches the agent that works it.
- `operator-only`: the operator's own work or decision. `reserve <n>` and `open --reserve`
  set it, and only the operator lifts it, with `reserve <n> --clear`. The `findings.py` allow
  entry in the dotfiles repo's `settings.base.json` admits `assist` and leaves `reserve`
  out, so auto mode refuses an agent's `reserve --clear`.
  `scripts/dev/findings_lib/plans.py:plan_lift` refuses `assist --done` on an
  `operator-only` issue, and `scripts/dev/findings_lib/plans.py:plan_hold` refuses to turn
  one into `operator-assist`, so admitting the `assist` verb admits nothing the operator
  holds alone.

A date is not a label. It is the Not Before issue field, a date field the account owns, which
`defer` and `open --not-before` set. It means "workable on that date, not earlier" and it
expires by comparison: `next` and `claim` read it against today's UTC date, so nobody clears
it. An operator hold does not expire, so use a date for work that only has to wait.
Severity is the Severity issue field, `High`, `Medium` or `Low`, which `open --severity` sets.
A kind is the issue's type: `open --kind gap` sets Gap, `improvement` sets Improvement and
`feature` sets GitHub's own Feature. The operator created Gap and Improvement under
Settings > Planning > Issue types.
A domain is the Domain issue field, one option per reviewer domain in
`scripts/dev/findings_lib/issue_model.py:DOMAINS`, which `open --domain` sets.

None of the four is a label, and no reader takes a label for any of them.
`gh issue list --json` returns the type as `issueType`.
`gh issue list --json` cannot return an issue field, so every loader in
`findings_lib/gh_calls.py` adds them with `attach_fields`, one aliased GraphQL read per 100
issues. A failed read fails the
command, because an issue missing its date reads as not deferred, and `next` would offer it.

Issue search filters a field directly, as `field."not before":>2026-12-01`. `findings.py next --waiting` lists every deferred issue with its date.
With nothing free, `findings.py next` lists them too, and the session clears a date whose reason
is gone. It keeps a date that waits for measured data
(`scripts/dev/tests/findings/test_findings_defer.py::test_next_lists_the_waiting_issues_when_nothing_is_free`).

A date is the wrong tool for work that waits on another issue. A guessed date either expires
before that work lands or holds the issue back after it has. `findings.py block <n> --on <m>`
records GitHub's native "blocked by" relationship instead. `next` and `claim` read it from the
`blockedBy` field of the same `gh issue list` call that returns the labels, and withhold the
issue while any blocker is open. An issue frees itself when its last blocker closes, so nobody
clears the relationship. The issue page and the Project board show a "Blocked" badge from it,
and `findings.py next --waiting` lists it. Work that waits on a set of
changes with no issue needs one filed first, because only an issue can block. A block and a
date can apply together, as for work that waits on an issue and then on a retention period;
`next` offers the issue once both have passed.

## The claim record

A claim is a **comment**, following the machine-readable trailer convention
`issue_model.trailer()` already uses for fingerprints:

```
Claimed by `worktree-issue-1132` (session `cse_01ABC…`) at 2026-09-05T18:40Z

Claim: `worktree-issue-1132`
```

A release is the matching form:

```
Released by `worktree-issue-1132` at 2026-09-05T21:02Z — landed in #1270

Released: `worktree-issue-1132`
```

Reading who holds an issue means folding the comment list forward in `createdAt` order: a
`Claim:` line opens if no claim is open already, and a matching `Released:` line closes.
`ordered_comments` compares instants, not strings, so `Z` and `+00:00` spellings of one
moment tie, and a tie keeps gh's order.

**The first writer wins, not the last.** gh returns comments in `createdAt` order, so the
earlier of two racing claims is the earlier comment. Letting a later claim overwrite a live
one would mean a session could take an issue out from under another by claiming it again —
and worse, the first claimant's own `release` would then be refused, so it could not clean up
after losing.

**Why a comment rather than a body edit.** Comments are append-only and carry `createdAt`.
Two sessions commenting concurrently both succeed and the ordering is total, so a read-back
settles which one holds the issue. Two sessions editing a body race, and the loser's write
disappears with no trace.

**Why no compare-and-swap.** GitHub offers none, and the fan-out does not need one: the
orchestrator claims every issue of a batch *before* that batch's agent starts, so a fan-out has
no internal race. `fanout.py place launch` takes those claims itself. The only residual race is between independent ad-hoc sessions, where the
cost of losing is a duplicated triage rather than corruption. The read-back handles it —
the session whose claim comment sorts first holds the issue, and the loser releases.

## The Project board follows the issue

The "Server Issue Tracking" Project shows every open finding. `findings_lib/board.py` derives
one field from the issue alone: **Status**, which is `Done` once the issue is closed, `In
Progress` while a worktree holds the issue's `Claim:` comment or an open pull request names it
as closing, and `Todo` otherwise.

The board shows Severity and Not Before as columns read from the issue fields, so nothing
keeps a copy of them in step. The account owns their definitions: the operator created both
under Settings > Planning > Issue fields, with Public visibility. The gh token cannot read or
create the account's definitions, but a repository's GraphQL `issueFields` connection lists
them, which is what `gh_calls.set_fields` reads; a missing field or option fails the write with a line naming
where to add it.

The board's Status is the one claim state a person reads. GitHub shows it in each issue's
sidebar and logs its changes on the issue's timeline. It is not the issue's own `status`
field, which is a preview this account cannot set through the API, so GitHub reserves the
name `Status` and an issue field cannot take it.

`findings.main` records every issue a subcommand writes to through `gh issue
edit|close|reopen|create|comment`. When the subcommand returns, `main` syncs those issues' board items
and adds an issue the board lacks. So `claim` moves an issue to `In Progress`, and `release`,
`reap`, an operator hold and a stale-claim takeover move it back, with no per-command board code. A
dry run writes nothing, so it syncs nothing. Another repo's register (`--repo`) has no board,
so it is skipped.

The issue stays the record: `next`, `claim` and the fan-out never read the board. A board
write that fails therefore prints one warning naming the issues and leaves the exit code
alone. `findings.py sync-board [<n> ...]` repairs the board, and with no numbers it checks
every open issue. One path changes an issue without the board: a session whose gh token cannot
reach it, such as one run as the `claude` user. To catch it, `homelab-board-sync.timer` on
daniel-box runs `sync-board` over every open issue hourly, as `ubuntu`
(`hosts/components/board-sync/`). Writing the board needs the `project` scope on the gh token,
which the `ubuntu` user's token carries.

A fan-out batch's gh token on daniel-server lacks that scope, and the batch does not get it.
The batch's board write waits for the timer instead. `findings_lib/board.py:board_warning`
prints nothing for a refusal that names a missing project scope, so an issue a batch files
reaches the board within the hour. The timer reads open issues only, so the warning still
names an issue the command closed, for a session with the scope to run `sync-board` on. An explicit `findings.py sync-board` still counts the
refusal as a failure and exits 1, so the timer reports a token that loses the scope.

## Staleness: a claim expires with its worktree, not with a pid

A claim is reclaimable when either holds:

- the worktree it names is absent from `git worktree list`, or
- `lib.worktrees.classify` already judges that worktree REMOVABLE — merged into `origin/master`,
  clean, and holding no live session lock — and no live process works in it.

The last condition covers a session the Claude desktop app starts. The app creates the
session's worktree itself, unlocked, on a `claude/<name>` branch. Between a clean commit and
the next edit that tree reads merged, clean and unlocked. So `claim_is_live` in
`scripts/dev/findings_lib/claim.py` also holds a tree that a process this user can read has
as its cwd or `CLAUDE_PROJECT_DIR`, through `lib.worktrees.held_by_readable_process`. An
unreadable process counts for nothing there, unlike in `remove`, because a hold with no
evidence would stop `reap` releasing any claim. The main worktree is never held this way:
every session tree sits under it, sessions also run in it, and its branch is `master`, which
no claim may name.

A claim names a branch, in either session form: `worktree-<name>` from `EnterWorktree` or
`claude/<name>` from the desktop app (`scripts/lib/worktree_owner.py:SESSION_BRANCH_PREFIXES`).
The pruner's branch sweep deletes an orphan branch of either form once its work is on
`origin/master`. It keeps a branch that any open claim names, or that an open PR has as its
head, and it keeps every landed branch when it cannot read the claims or the open PRs.
`scripts/dev/held_branches.py` prints both lists, and the policy file names it as the
pruner's `branch_holds` command. A stale claim therefore holds its branch
until `reap` releases the claim.

A claim is **not** reclaimable when the named worktree still exists with uncommitted changes,
even if its lock owner is dead. A restart can kill every agent while each worktree keeps its
edits, and expiring those claims would hand half-finished issues to a second agent. For the same
reason there is no heartbeat and no TTL.

Reusing `lib.worktrees` is what makes this self-healing without either. The staleness
question — is this worktree done with — is a question that module already answers for
the worktree pruner, and `session-health.py` already imports it from outside `scripts/`.

A claim on another repo's register is judged against that repo's worktrees. With
`--repo DanielH2018/dotfiles`, `findings.py` reads `git worktree list` in the chezmoi checkout
and merges against its `origin/main`, through the checkout table `REGISTER_CHECKOUTS` in
`scripts/dev/fanout_lib/target.py`. A repo missing from that table makes `claim`,
`claims`, `reap` and `next` exit 2. Against this repo's worktrees, every claim on it would
name a branch nothing here has checked out, so each would read as stale.

## Commands

`findings.py --help` lists the subcommands, and `findings.py <cmd> --help` owns each one's
flags. This page does not restate the flags, because a third copy drifts whenever a flag changes.
`findings_lib/command_table.py:SUBCOMMANDS` lists each subcommand's declaration beside its handler.

Each module behind the CLI says what it holds in its docstring. The argv goes in
`findings_lib/plans.py`, the parsing in `findings_lib/issue_model.py`, and the `gh` calls in
`findings_lib/gh_calls.py`. Every write command has a dry-run mode that plans and writes nothing.

Four design rules hold across the subcommands, and no docstring states them:

- **The register is the operator's issues and the scheduled workflows' reports.** Any
  collaborator can open a `claude`-labelled issue, and `next`, `show` and `claim` hand its
  body to a session as work. Every list skips an issue another
  account opened, and names each skipped issue and its author on stderr. Reading one such
  issue by number exits with an error. `REGISTER_AUTHOR` in `findings_lib/issue_model.py`
  names the account. Issues that `claudemachineacct1`, the agent's GitHub account, files are
  skipped too, so a session running as the `claude` agent user files findings that `next`
  does not offer.
- **A workflow report is admitted on its author and its label together.**
  `scripts/dev/scheduled_report.py:create_issue` opens each red-run and stopped-schedule
  issue as github-actions, with the `claude` and `workflow-report` labels and a fingerprint
  trailer. `scripts/dev/findings_lib/issue_model.py:Issue.admitted` keeps such an issue, and
  `scripts/dev/findings_lib/issue_model.py:DECIDED: a workflow report is admitted` holds the
  trust rule. A report with no Severity field ranks as high. A green run closes the report,
  which strands any claim on a closed issue that no view reads, and the next red run opens a
  new issue. Each later red run's failing list is a github-actions comment, so read the
  comments as well as the body.

- **A claim that reads stale the moment it lands is worse than no claim.** It reads as
  protection while `next` re-offers the issue and `reap` releases it. So `claim` checks the
  worktree it is given before it writes. A name that matches no branch fails that check, and
  so does a branch git never locks, such as `master`.
- **No view hides a row.** `list` marks held, deferred and claimed issues instead of dropping
  them, and `next` counts the waiting ones, which `--waiting` lists. A hidden issue would be lost
  to everyone, including the operator who reserved it. An issue
  that an open project reserves is counted by `next` and marked by `list` for the same reason.
- **Every path that closes or reopens an issue releases its claim.** `claims`, `reap` and
  `next` read only open issues, so a claim stranded on a closed issue leaves every view at once.
  A PR body's `Closes #<n>` posts no release, and the next re-observation that reopens the issue
  would otherwise bring the claim back live.

## Session milestones and project milestones

A session milestone is a GitHub milestone that groups one branch's focused work.
`findings.py milestone start "<title>" --worktree <branch>` opens it, and no other command
makes a branch one. `claim` files the branch's issues under it. The `session-milestone` workflow files the
branch's PR, and files a fan-out batch's PR under the milestone of the issue that PR closes.
The workflow closes the milestone once nothing in it is open, and a later claim or PR
reopens it. The milestone's description names its branch. The tools touch a milestone whose
description they can parse, and a group, which *A group is a backlog no branch owns*
describes. `scripts/dev/findings_lib/milestone.py` owns the scheme.

A session milestone holds only claimed issues: `release`, `reap` and an operator hold take an issue
back out. So it cannot hold work nobody has started.

A project milestone is a session milestone that also holds a backlog.
`milestone start --project "<title>" --worktree <branch>` opens one, and its description
says `project` where a session milestone's says `session`. One sub-coordinator session owns
one project: the project is that session's milestone, and the session runs `issue-fanout`
over the project's backlog. A project differs from a session milestone in five ways:

- `milestone add <n...>` files unclaimed issues in the backlog. It refuses a closed issue,
  a claimed issue, and an issue that another open milestone holds. The refusal names the
  command that takes the issue out of that milestone. A closed milestone holds nothing, so
  `add` moves an issue that a closed project left behind, as `next --milestone none` offers
  it.
- `release`, `reap` and an operator hold leave the issue in the project. A batch that fails and
  releases its issue returns that issue to the backlog.
- An open project reserves its backlog for its branch. *An open project reserves its
  backlog* has the rule.
- A claim by another branch leaves the issue in an open project. Such a claim exists only
  when it predates the issue's filing in the project. The claimer's own session milestone
  does not take the issue out of the backlog. Once the project has closed, a claim files
  the issue under the claimer's milestone, as `milestone add` does.
- `next --milestone "<title>"` lists the project's free issues, and `list` and `new-issues`
  take the same flag. `--milestone none` selects the issues that no open milestone holds,
  which is the pool a root session assigns from. A title that no milestone has exits 64
  rather than printing an empty list. `cc-wait findings --milestone "<title>"` waits on one
  project and on the pool. It ends on a free project issue its start did not see, including
  an older issue that `milestone add` files later. It ends on a free pool issue that is not
  `solo_only` and that it has not read before. It takes no `--after`.
  `scripts/dev/findings_lib/new_issue_probe.py:read_project` has both baselines.

Claim filing, PR joining, the close at zero open items and `reap` treat both forms alike. A
project with issues in its backlog has open items, so it stays open while its backlog lasts.

### A migration's retirement manifest

A migration that lands as many PRs leaves dead names behind, because no slice can delete a
name that another slice still calls. So a project that retires names across several PRs
declares them in its first slice. The list lives in a tracked `<migration>.retirements.yml`
beside the migration's plan, and `scripts/lib/facts/retirements.py:Manifest` defines its
four keys. A list is deleted when its migration's work closes.

- `scripts/lib/facts/retirements.py:census` counts the references left to each name. It
  searches every tracked file and path, except the ADRs, the archive, the paths the
  docs-refresh cron stages and `**HISTORY —` prose.
- `scripts/dev/repo_guards.py` prints the counts as a `retired names:` line while the
  slices land. The line is advice and changes no exit code.
- The last slice's PR, which the manifest names as `landed_by`, sets `landed: true`.
  From then on
  `scripts/lib/tests/facts/test_facts_retirements.py::test_a_landed_migration_leaves_no_reference_to_what_it_retired`
  fails while any reference remains. The migration finds its own leftovers, rather than a
  sweep weeks later.
- A slice that decides to keep a listed name drops it from the manifest in the same PR.

### An open project reserves its backlog

An issue filed in branch X's open project milestone is offered to branch X's runs only, and
only they can claim it. `findings_lib/milestone.py:reservations` is the one place that
decides who may take an issue. `next`, `list`, `new-issues` and `claim` all read it, and a
fan-out batch claims through `claim`.

- `next` without `--milestone` does not offer a reserved issue. It counts the reserved
  issues that are otherwise free on one line, by project:

    ```text
    2 reserved by a project (2 in `Alert noise`); --milestone "<title>" to list
    ```

    With `--json` the line goes to stderr, so the array stays the free set.
  `next --milestone "<title>"` lists the project's own backlog as before. `new-issues`
  reads the same free set, so a plain `cc-wait findings` does not end on a project's issue.

- `list` marks a reserved issue `[project:<title>]`.
- `claim --worktree <branch>` refuses a reserved issue with exit 3, and names the project
  and its branch. The project's own branch claims it. So does each of that branch's fan-out
  batches. `fanout.py place launch` claims a server batch under the orchestrator's branch.
  It claims another repo's batch under the batch's own branch, with
  `--launched-by <orchestrator branch>`, and a project that branch owns admits the claim.
  The issue stays in the project. A batch from any other orchestrator is refused at launch
  with `claim refused (3): #<n> refused: reserved by project ...`.
- `claim` does not reap a stale claim on a reserved issue, because the reap would free
  nothing for the claimer. A claim that a branch already holds stands, and re-running it
  writes nothing.
- A closed project reserves nothing. A session milestone reserves nothing either: it holds
  only what its branch already claimed.

The way out is `milestone remove <n> --worktree <the project's branch>`, which the refusal
names. It takes the issue out of the backlog, and any branch can then claim it. `claim` has
no flag that overrides the reservation for another branch: the operator lifts it where it
is recorded, as `reserve <n> --clear` lifts an `operator-only` label. `--launched-by` admits only
the batches the project's own branch launched.

gh's issue JSON carries a milestone's title and description but not its state. So
`reservations` reads the open milestones, and only when an issue sits in another branch's
project. A register with no project costs no extra read.

Each way in has a way out:

- `milestone add` is reversed by `milestone remove <n...>`, which refuses a claimed issue.
  To take a claimed issue out, `release` it first. `milestone add` is also what reserves an
  issue, so `milestone remove` is what frees it for other branches.
- `milestone start` is reversed by `milestone close`, and `start` with the same title
  reopens the closed milestone. `milestone status` prints the form, then
  the milestone's open and closed issues, then its open and closed PRs as a separate pair
  (`scripts/dev/findings_lib/milestone.py:counts`).
- No command converts a milestone between the session and project forms. `start` refuses a
  title the branch already holds in the other form. To change form, close the milestone and
  start the other form under another title.
- `milestone group` is reversed by `milestone close --group "<title>"`, and `group` with
  the same title reopens it. `milestone status --group "<title>"` shows it.
- `milestone start --project` adopting a group or a project is reversed by `milestone
  disown --worktree <branch>`. `milestone status --worktree <branch>` shows the result.

A project is the sub-coordinator's session milestone, not a second kind of milestone, because a
milestone with no owning branch cannot take a claim, close when its work finishes, or reopen. A
backlog that nobody runs yet is a group.

### A group is a backlog no branch owns

`findings.py milestone group "<title>" <n...>` makes a group and files the issues in it. It
takes no `--worktree`. A group differs from a project in three ways:

- It reserves nothing. `reservations` reads only a project, so a plain `next` offers a
  group's issues and any branch claims them.
- Its issues leave `next --milestone none`, which lists only issues no open milestone holds.
  `next --milestone "<title>"` lists them.
- Nothing closes it on its own. The workflow and `reap` close only a milestone a branch
  owns, so a group stays open while it is empty.
- `status`, `close`, `add` and `remove` name it with `--group "<title>"` in place of
  `--worktree <branch>`. `milestone add` and `milestone remove` apply the same refusals as
  they do for a project.

`scripts/dev/findings_lib/milestone.py:is_group` reads a group by its description, which is
`GROUP_DESCRIPTION` or blank. A milestone made by hand with no description is therefore a
group. A milestone with a description of its own is not, and no command adopts or changes
it.

`milestone start --project "<title>" --worktree <branch>` adopts a milestone of that title
in two cases, and `scripts/dev/findings_lib/milestone.py:start` owns both:

- The milestone is a group. `start` writes the branch's project description and opens the
  milestone. The backlog stays in it and is reserved from then on.
- The milestone is another branch's project, and nothing holds that branch. The test is the
  one `reap` applies before it closes an idle milestone,
  `scripts/dev/findings_lib/claim.py:branch_is_held`: a worktree on either host holds the
  branch, or the other host cannot be read.

`start` refuses a project whose owner is live, and names the owner and the command that
hands the project on. It refuses a session milestone of another branch outright. A plain
`start` without `--project` adopts nothing and names the flag.

`milestone disown --worktree <branch>` returns the branch's open project to a group without
closing it. The backlog stays, the reservation ends, and another branch's `start --project`
adopts it. Issues the branch still claims stay claimed.

## What a fan-out agent may not do

A fanned-out agent may close an issue with `close --fixed --pr <n>` and nothing else.

`--refuted` and `--accepted` are terminal: `plan_open` returns early on both, so the fingerprint
can never be re-filed. An agent holding that authority could permanently bury a real finding,
and the burial would be invisible — the next review simply never re-files it. Both stay
operator-only.

This is a rule in the skill brief, not a flag guard, per the repo's escalation ladder: a check
is what a rule becomes after it has actually been violated.

## Attribution: the worktree name is the record

A worktree's name carries the issues it is working, so the mapping is derived rather than
recorded a second time:

| Case | Worktree | Branch |
|---|---|---|
| One issue | `issue-1132` | `worktree-issue-1132` |
| Several | `issue-1132+1140+1175` | `worktree-issue-1132+1140+1175` |

`EnterWorktree` allows letters, digits, dots, underscores and dashes, up to 64 characters,
which bounds a multi-issue name at roughly five issues.

What this buys:

- **Issue → session** is the `Claim:` comment.
- The `session-health.py` banner prints `worktree-issue-1132` where it prints
  `worktree-agent-a1f5b5e3cdf2f9684` today, so the other-live-sessions list becomes readable
  at a glance.
- The worktree pruner reports the same way.
- The PR body carries `Closes #1132`, so the merge closes the issue and the `land.sh` verdict
  attaches to it.

### Measured: a subagent cannot own a named worktree

The naming table above describes what an operator-driven session does. **A fanned-out subagent
cannot reach it.** Measured 2026-09-05 with one probe agent:

| Mechanism | Result |
|---|---|
| Agent calls `EnterWorktree` with `name:` | Refused. "EnterWorktree cannot create a worktree from a subagent with a cwd override (isolation: "worktree" or explicit cwd) — it would mutate the parent session's process-wide working directory." |
| Agent calls `EnterWorktree` with `path:` into a pre-created worktree | Accepted by the tool, then every subsequent command refused: "This agent is isolated in the worktree … Refusing to run it there." |

The refusal names a third mechanism — spawn the agent with `cwd` set to the worktree — but the
Agent tool as exposed here takes no `cwd` parameter. So a fanned-out agent gets the
auto-generated `agent-a0291ece…` name and keeps it.

**What this costs, and what it does not.** Issue-to-session attribution is unaffected: the
claim comment records whatever worktree name the agent reports, auto-generated or not, and
`claims` renders the mapping. Session-to-issue attribution loses the readable branch name, and
a `.claim` label restores it (see *Labels for worktrees Claude Code named* below).

**An orchestrator reads its own claims with `claims --worktree <its branch>`.** The filter keeps
the claims that branch holds and adds the branch of every standing batch a `fanout.py place
launch` run under it started in the same register, read from the run manifests. A batch in this
repo is claimed under the orchestrator's branch, so the branch alone covers it. A dotfiles batch
is claimed under its own branch, and only the manifest ties it back. The filter counts the claims
it drops rather than hiding them, so an empty result does not read as a register with nothing claimed.

A session an operator drives can still name its own worktree `issue-1132`, because it has no
cwd override. Only the fan-out is constrained.

### Labels for worktrees Claude Code named

Claude Code names a worktree itself on two paths, and neither takes a name from the caller.
An `Agent` call with `isolation: "worktree"` gets `agent-<agentId>`. A Remote Control session
gets `bridge-<sessionId>`, created before the phone sends its first prompt, so no description
exists to name it from. No `worktree.*` setting changes either name.

A session in such a tree runs `scripts/dev/label_worktree.py`, which writes a one-line `.claim`
at the worktree root. The root deny in `.gitignore` keeps the file out of every commit, and it
is removed with the tree. The script refuses a checkout outside `.claude/worktrees/`, because
one untracked file in the primary checkout parks `homelab-checkout-sync`. Three places print the label
beside the name, with no network call:

- `session-health.py`'s other-live-sessions list.
- The worktree pruner, in both `--brief` and the long report, through the policy's
  `label_file`.
- `session-health.py`'s own-tree prompt. A session that starts in an unlabelled `agent-` or
  `bridge-` tree is told to label it once it knows its task, which is how a Remote Control
  session learns to do it.

The local fan-out brief makes the label the agent's first act, beside the `Worked by` comment.

`DECIDED:` the names stay generated, and a label sits beside them. A `WorktreeCreate` hook can
choose the directory, but it replaces worktree creation for every session in every repo. It
would have to redo what `worktree.baseRef: fresh` does, keep the `worktree-<name>` branch shape
that `lib/worktree_owner.py` and the worktree pruner parse, and delete its own branches,
which Claude Code never does for a hook-created worktree. Its input carries only `name`,
`session_id`, `transcript_path` and `cwd` (Claude Code 2.1.296), so it cannot tell which of
several parallel `Agent` calls a given `agent-<id>` belongs to.

## Placement across hosts

`scripts/dev/fanout.py place` names each worktree `fanout-<batch>` because it creates the
worktree itself rather than going through the Agent tool, which only ever produces the
`agent-<hash>` name above. Claims stay under the orchestrator's own worktree, because daniel-box can judge
whether that claim is stale. For a worktree that only daniel-server has, `findings.py` can see
the registration and hold the claim, but it cannot judge it. The agent stops at
`gh pr create` on either host, and its review pipeline decides whether the PR lands (*Who lands a
batch's PR*, below). The manifest under
`~/.claude/fanout/<run-id>.json` is what `status`, `clean`, and the SessionStart banner's
`remote_fanout_lines` (`.claude/hooks/hooklib/worktree_lines.py`) all read to find a fan-out's
live worktrees on the other host.

A reader keeps the batch keys it does not know. `Batch.from_json` in
`scripts/dev/fanout_lib/manifest.py` holds them in `Batch.extra`, and `Batch.to_json` writes
them back beside the fields, so a `clean` run by one build does not erase what another build
recorded. `to_json` never nests them under an `extra` key, because a reader that passes every
key to the `Batch` constructor skips the whole run on a key it has no field for.

`scripts/dev/fanout_lib/manifest.py:record` saves a change to one batch, under a lock and over
what the file holds. So a clean that runs for minutes keeps what `place resume` or
`place abandon` saved meanwhile.

A batch's `batch`, `host`, `worktree`, `branch` and `unit` are plain words: letters, digits
and `_+./:@-`, with no leading `-`. So are a run's `run_id` and `orchestrator_branch`. The
fan-out commands name these fields unquoted in the shell text they run on a host, and a
manifest is a file on disk. `Batch` and `Manifest` in `scripts/dev/fanout_lib/manifest.py`
raise `ValueError` for any other value, so `load` refuses that run and `all_runs` skips it:
`status`, `clean`, the sweep and the launch gates never build a command from it
(`scripts/dev/tests/fanout_status/test_fanout_runs.py::test_a_batch_field_a_command_names_must_be_a_plain_word`).
A command builder therefore neither quotes nor checks a manifest field.

### One launch at a time, and files held across runs

Several coordinators launch from one host as one user: a root session, and one
sub-coordinator per project. Each calls `fanout.py place launch`, and each reads the same
manifest directory. Two rules keep their launches apart.

**One launch runs at a time.** `launch` takes an exclusive `flock` on `launch.lock` in the
manifest directory before its first gate and holds it through its last manifest save
(`scripts/dev/fanout_lib/launch_lock.py:held`). Without the lock, two launches both read
the manifests before either saves, so both pass the live-batch cap. Refill waits make that
overlap the normal case, because every waiting coordinator wakes on the same freed slot. A
launch that waits `scripts/dev/fanout_lib/launch_lock.py:WAIT_S` seconds without the lock
exits `scripts/lib/exit_codes.py:FANOUT_PLACE_LOCK_TIMEOUT` and prints the holder's pid and
run id. The kernel releases the lock when its holder exits, so a killed launch leaves
nothing to clear. The `fanout-headroom` wait source reads `full` while a launch holds the
lock (`scripts/dev/fanout_lib/launch_lock.py:holder`). The lock also makes run ids unique:
`scripts/dev/fanout_lib/manifest.py:unused_run_id` picks the id once the lock is held.
Without that, two launches started in one second share an id, and the second saves over the
first's manifest.

The lock covers the launches that share a manifest directory, which is one user on one
host. A launch from another host, or as another user, takes a different lock and reads
different manifests. Every coordinator runs on daniel-box as `ubuntu`, so one lock covers
them all.

**A live batch holds the files it cites and the files its open PR has edited.** `launch`
records on each batch the files its issues cite (`Batch.cited_paths`), resolved as the
within-launch check resolves them (`scripts/dev/fanout_lib/launch_gates.py:batch_paths`).
The files a batch has edited are the files its open PR changes, which
`scripts/dev/fanout_lib/transport.py:open_pr_files` reads from GitHub at each launch.
`scripts/dev/fanout_lib/launch_gates.py:refuse_live_shared_files` then refuses a launch
that cites a file a live batch in another run holds. The launch's own side is the files its
issues cite, because its agents have edited nothing yet. The refusal names the file, the
run and the orchestrator branch the run was launched under, and says whether the live batch
cites the file or has edited it
(`scripts/dev/tests/fanout/test_fanout_launch_gates.py::test_launch_refuses_a_file_the_open_pr_of_a_batch_in_another_run_has_edited`).
Ask that coordinator to finish or release its batch. Do not clean another coordinator's
run.

A batch is live for this rule while its unit is active or its branch has an open PR. An
uncleaned batch is not live for that reason alone, because many finished batches stand
uncleaned. A parked batch has an open PR, so it keeps
its files. The gate reads the open PRs and the files each changes with one `gh pr list`
call, which costs the same GraphQL point as reading the branches alone. That call returns
at most 100 files of a PR, so a PR that changes more, on a standing batch's branch, costs
one paginated REST read for the rest. The gate reads a unit's state only for a batch with
no open PR that could collide. A read that fails refuses the launch. A batch saved before
`cited_paths` has its issue bodies fetched instead.

`--allow-shared-file <path>` excuses a path here as it does within one launch, and the
launch records the path on the new batch as `Batch.excused_paths`, where the holder's
coordinator can read it with `place runs --json`.
`scripts/dev/fanout_lib/launch_gates.py:excusable` rules out every file under
`secrets/values/`: each is one encrypted document, and two branches that edit it cannot be
rebased over each other.

`scripts/dev/findings_lib/cited_refs.py:cited_paths` is the one reading of an issue body
that both gates, the brief and the `paths` field of `next --json` share. It resolves each
citation against the files `git ls-files` lists. A path from the repo root counts as
written. A path from a subdirectory, such as `fanout_lib/clean.py`, counts as the one
tracked file that ends with it. A filename with no directory counts only when it stands
alone in an inline code span and exactly one tracked file has that name: `` `ci.yml` ``
holds `.github/workflows/ci.yml`.

The rule has four known limits:

- **A batch that has opened no PR holds only the files it cites.** An agent pushes its
  branch when it opens its PR, so GitHub has none of its edits before then. Two batches
  that run at once and cite different files can still edit one. A launch is compared by
  its cited files for the same reason, so a file it goes on to edit without citing is
  checked against nothing.
- **A change that lands on master is not a live batch.** The gate compares batches, so a
  file master changes under a running batch is held by nothing. That batch finds out at
  its landing, as a red CI run or a `merge-conflict` verdict, and `fanout.py place resume`
  covers the second.
- **A filename that several tracked files share holds nothing.** `` `main.yml` `` and
  `` `CLAUDE.md` `` name dozens of files, so `cited_paths` drops them, and so it drops a
  filename written outside a code span. An issue that means one of those files must spell
  its path. In the other direction, a file an issue names only in passing is held like one
  it edits, as a full path always was; `--allow-shared-file` excuses it.
- **A batch that ended with no PR holds nothing, and a resumed one still holds nothing.**
  Someone who resumes such a batch by hand edits files a later launch was free to take,
  until the resumed work opens a PR.

The dispatcher scores a host on memory headroom, and an agent is throttled by two cgroup caps
rather than one: `user.slice`, the fleet, and its user's `user-<uid>.slice`, the login plane it runs in as
a transient user service. It reads both and takes the smaller headroom, so the tighter cap
decides and a host the fleet number alone would allow can still be refused. A cgroup's file
cache counts as headroom, because the kernel drops it before `memory.high` throttles anyone
(`scripts/dev/tests/fanout/test_fanout_placement.py::test_a_slices_file_cache_is_not_memory_it_holds`).
Each placement
spends one 2 GiB reservation (`RESERVATION_BYTES` in `scripts/dev/fanout_lib/placement.py`),
and the host with the most left takes the next batch.

On daniel-box, the control-plane node, placement also reads the host's `MemAvailable`. It
admits a batch only if at least 8 GiB would remain after the batch's reservation. k3s runs outside both cgroups,
so only the host-wide number sees its share. An unreadable `MemAvailable` refuses daniel-box,
and daniel-server keeps the cgroup rule alone. `fanout.py place read` prints the value as
`mem_available=`. The reading cannot see a batch launched a minute ago that has not grown
yet; the live-batch cap (`launch_gates.py:over_live_batch_cap`) covers that gap.
`docs/claude/sessions/claude-code-rc-caps.md` says why the floor is there.

Each batch unit also carries its own runaway limits on memory, swap and PIDs, set in
`systemd_run_command` in `scripts/dev/fanout_lib/launch.py`. The memory limit is a multiple of
the reservation, so a batch that placement priced as normal never reaches it. A batch that
does reach it is OOM-killed alone, and `status` prints its line as `failed … result=oom-kill`.
[Claude Batches Run on the Hosts](../../adr/0027-fanout-batches-stay-on-host-cgroups.md) records why the limits sit on host
cgroups rather than on k8s pods.

`clean` records each removal in the manifest, because the act destroys its own evidence: the
remote leg reads the worktree it deletes, so a later pass has nothing left to ask. A batch
already removed is skipped without an ssh call, `status` reports it as `cleaned` rather than
reading a host whose report file went with the worktree. Once every batch is removed, the
manifest moves into `~/.claude/fanout/retired/`, out of every listing, and `status` still
reads the run as cleaned.

`clean` runs each batch's leg on the batch's host in one ssh call
(`scripts/dev/fanout_lib/clean.py:remote_clean_command`). The leg fetches master, archives
`origin/master`'s `scripts/` into a temporary directory, runs `fanout.py place clean-one` from
that snapshot and removes the directory. `clean-one` answers a standing tree and a gone one,
and `abandon` runs the same leg with `--discard`. So the code that judges a batch is master's on both
hosts, whatever commit the host's primary checkout stands at. `homelab-checkout-sync` moves
each host's primary checkout only to a green commit, and a parked sync leaves it further
behind. The snapshot costs about 0.1 seconds and 30 MB of temporary space per leg, and adds
no ssh call. The sweep that the ruling timer runs (`clean.sweep_runs`) uses the same leg.

### A batch's landing log

A batch's landing logs sit in `/tmp/homelab-landings-<user>/<checkout>-fanout-<batch>/`, outside
its worktree, so `place clean` leaves them (`scripts/deploy_tools/land_lib/detach.py:batch_log_path`).
`<checkout>` is the repo checkout's directory name. They stay until the next reboot or 10 days,
whichever comes first (`docs/deploy/landing/landing.md`). The deploy UI's landing log list does
not read these subdirectories.

### A parked batch

A batch ends `parked` when another PR's `DEPLOY_HOLD`, or a merge rule, stopped its landing. It
is not resumed and not reported as `needs-input`, because the hold is not its to fix and no
person has a question to answer. The batch does not wait in its unit for the hold to clear,
because a wait holds its 2 GiB reservation and counts as a live batch.

The session that owns the batch re-lands it, with the command the batch's final line names:

```bash
cc-wait landing-clear
./scripts/deploy_tools/land.sh --pr <n> --arm-merge --await-merge --detach && cc-wait land <n>
```

The batch never clears the hold. `place clean` keeps a parked batch whose PR has
not merged, because removing its tree would free the issues for a second batch. To give up on a
parked batch, run `abandon`.

### A host joins once its signing key is registered

The repo's ruleset requires a verified commit signature, so `launch` places no batch on a host
whose signing key GitHub does not hold. The operator registers it once, on that host:

```bash
gh ssh-key add ~/.ssh/id_ed25519.pub --type signing
```

`fanout.py place read` prints each host's verdict as `signing=ok|unverified|unknown`.

## The coordinator tree

A coordinator tree runs several projects at once. One root session sets the order across
projects, and one sub-coordinator session per project runs `issue-fanout` over that
project's milestone. `.claude/skills/coordinate/SKILL.md` holds what each role does. This
section covers the shape of the tree, who lands which PR, and what the design does not cover.

### Target shape

```text
daniel-box, user ubuntu, one SSH connection
root coordinator                 primary checkout, edits nothing, talks to the operator
├── sub-coordinator: project A   own locked worktree, holds the project's context
│   └── fanout.py place launch   places each batch on the host with headroom
│       ├── batch on daniel-box     → PR → its own land.sh
│       └── batch on daniel-server  → PR → its own land.sh
└── sub-coordinator: project B
    └── fanout.py place launch
        └── batch on either host
```

A PR that a batch's own pipeline holds is landed by its sub-coordinator.

Three rules give the tree that shape:

- **The workers are fan-out batches, not app sessions.** `fanout.py place launch` starts
  each batch as a headless systemd unit, so the app's rule on starting sessions does not
  apply to it. App worker sessions remain for work the operator steers by hand: a
  design-heavy issue, or a solo-only issue that cites the fan-out tooling.
- **Only the coordinators are pinned to daniel-box.** `launch` runs there and places each
  batch on whichever host has headroom. A daniel-server batch is recorded in daniel-box's
  manifests like any other, so the launch lock and the cross-run file gate cover it.
- **A project is the sub-coordinator's project milestone** (*Session milestones and project
  milestones*). The claims and the milestone both belong to the sub-coordinator's branch,
  so a restarted sub-coordinator reuses the same worktree and branch. While the project is
  open, its backlog is reserved for that branch (*An open project reserves its backlog*):
  an orchestrator outside the tree is not offered a project's issue and cannot claim one.

**A session is sized, not inherited.** A session that is started with no model inherits the
root's model, even for a doc edit. So every `start_session` call sets `model` and
`effort` from the tiers in the skill's *Root* section, which reuse the rungs of
`scripts/dev/fanout_lib/sizing.py:LADDER`. The skill holds the table and how to raise a tier.

Four mechanisms carry the tree:

- Launches are serialised and gated across runs (*One launch at a time, and files held across
  runs*).
- A batch that another project's hold stopped parks (*A parked batch*).
- A change to `k8s/services.yml` lands alone (`docs/deploy/landing/landing.md`, *Rules that
  refuse a merge*).
- A milestone holds a project's backlog.

### What the app allows a coordinator

- **The app refuses to start a session on a turn another session started.** A sub-coordinator
  therefore cannot start a session from the root's brief alone. Its workers are fan-out batches,
  which need no session start.
- **Recaps travel up one level at a time.** A worker wakes its sub-coordinator, and the
  sub-coordinator wakes the root. The root receives one recap per project, cut to about 400
  characters, which is why the skill fixes the recap's format.
- **The root lists only the sessions on its own SSH connection.** So the whole tree runs from one
  connection to daniel-box.

### Who lands a batch's PR

A review batch lands its own draft, on either host
(`scripts/dev/fanout_lib/brief.py:lands`). A batch run as the agent user does so only when the
PR passes `scripts/dev/fanout_lib/own_surface.py:pr_problems`
(`scripts/dev/fanout_lib/review/review_ci.py:pipeline_lands`). `claude-agent-user.md`, *Which batches run as `claude`*, says
which batches those are, and its *The approval floor* says who lands a PR that the agent's
lander refuses. Every PR its own pipeline did not land is the
sub-coordinator's to land with `land.sh`. No timer lands a PR, so a batch that dies between its
review and its landing waits for the session that started it.

A review resumes its batch once for a finding of severity medium or worse at confidence
`scripts/dev/fanout_lib/review/review_record.py:CONFIDENCE_FLOOR` or more. A finding that
survives that round at `scripts/dev/fanout_lib/review/review_record.py:HOLD_CONFIDENCE` or more
holds the PR.

A PR that waits on an operator ruling is landed by no path, on either host.
`scripts/dev/fanout_lib/operator_hold.py:hold` is the one check, and it holds a PR in five cases:

- The reviewer set `operator_ruling` in its structured output.
- The implementer ended on a `needs input:` or `failed:` line beside its PR. The PR comment says
  only that it asked a question, and the batch's report carries the text.
- The PR body has an unchecked box under a heading that names an operator or before-merge step,
  also when a sub-heading stands between the two. A box in a closed code block does not count.
- The PR body has a line from `operator_hold.py:HOLD_WORDING`, such as "Do not land this PR
  until the operator rules again."
- The PR body could not be read.

The sub-coordinator puts such a PR under `asks:`, not under failures. A long question is
shortened in `place status`, so read the whole of it in the PR's review comment.

`homelab-claude-fanout-server-lander.timer` on daniel-box, which this page calls the ruling
timer, rules on each open PR of a reviewed batch of the agent user. It lands nothing, and `place status`
prints the step for its ruling (`scripts/dev/fanout_lib/status.py:with_ruling`).

The table gives each way a review batch ends and who acts. A PR the pipeline did not land stays
open, and no timer lands it.

| How the batch ended | What `place status` reads | Who acts |
|---|---|---|
| The pipeline landed the PR | `landed`, or `done` | Nobody. Run `place clean <run-id>`. |
| `own_surface.pr_problems` holds the PR | `needs-input: #N is not landed`, with the next step. The PR is a draft with no CI, and its review comment says `Not landed by the pipeline:`. | The sub-coordinator, with `land.sh`, which marks the draft ready. An operator step goes to the operator. |
| The PR passes the rule and the batch did not land it | `needs-input: #N is not landed` | The sub-coordinator, with `land.sh`. |
| The head moved since the review | `needs-input`, naming both heads when a push was refused | The sub-coordinator reads the commits pushed since the review, pushes the worktree if the line says to, then runs `land.sh`. |
| CI stayed red after the batch's one resume | `needs-input`, naming the failed checks | The sub-coordinator reads the checks, then runs `land.sh` once they pass. |
| The review did not complete | `needs input: the review did not complete`. The PR is a draft with no CI. | The sub-coordinator reviews the diff, then runs `land.sh`. |
| A ruling is asked of the operator | `needs input: operator ruling asked` for an operator's batch, the reason for one of the agent user | The operator rules, then the sub-coordinator runs `land.sh`. |
| Another PR's hold or a merge rule stopped the landing | `parked` | The sub-coordinator (*A parked batch*). |
| The landing ended `merge-conflict` or `pr-ci-red` | `needs-input`, naming the files or the checks | The sub-coordinator, with `fanout.py place resume <run-id> <batch>`. |

`land.sh` refuses a second landing of a PR while one is live
(`docs/deploy/landing/landing.md`, *One landing of a PR at a time*).

A re-land of a PR that merged behind a hold starts no promotion, and clearing the hold
starts none either (`docs/deploy/landing/landing.md`, *A PR that merged behind a hold*). The skill states
that beside its re-land step, because a sub-coordinator that re-lands with nothing merged
since ends `deferred` after the whole promotion wait.

### A coordinator locks its own worktree

A coordinator edits nothing, so its worktree is clean and merged into `origin/master`.
`scripts/lib/worktrees.py:classify` calls such a tree removable once it holds no live
lock, and every claim under its branch then reads stale (*Staleness*). The project
milestone belongs to the same branch. So a sub-coordinator runs `git worktree lock` with a
reason that names its project.

`scripts/lib/worktrees.py:lock_is_live` reads a lock reason in three ways. A reason in
Claude Code's `(pid N start M)` form is live while that process runs. A reason that
`scripts/lib/fanout_lock.py:REASON` matches is live while its batch unit runs. Any other
reason counts as live until someone unlocks the tree. The coordinator's reason is the
third kind, so the lock outlives the session, and a restarted sub-coordinator finds its
claims still held. The way out is `git worktree unlock`, which the skill's last step runs.

The desktop app creates a session's worktree unlocked, and `EnterWorktree` creates one
locked with Claude Code's reason. The skill therefore locks first, and unlocks only when
git reports the tree as already locked.

### A project with no live sub-coordinator is reported

A coordinator's lock outlives its session, so nothing in the lock says the session is gone.
The dead project's `parked` batches and its unlanded PRs then wait on
nobody, and the root can start a replacement only on a turn the operator types.

`scripts/dev/fanout_lib/coordinators.py:projects` is the one read. A project is a worktree
whose lock reason opens with `scripts/lib/worktrees.py:COORDINATOR_LOCK`. A project the
operator ended is unlocked, so the read does not list it.

`scripts/lib/worktrees.py:has_live_session` decides whether a session holds the project. The
project is live while a process has its cwd or its `CLAUDE_PROJECT_DIR` inside the
worktree, read by `scripts/lib/worktrees.py:processes_using`. That is the read behind the
pruner's `in use by a live process` refusal. A desktop session keeps its process between
turns, so an idle sub-coordinator reads live. `classify` still reads the lock through
`lock_is_live`, so the weekly sweep keeps a dead project's worktree for its replacement.

For a project with no live session, the read names the branch, the worktree and each
batch `scripts/dev/fanout_lib/status.py:held_batches` returns: a `parked` batch, a PR
no landing took, or a running batch `throttled` over its MemoryHigh.
Two callers use it:

- `uv run python .claude/hooks/session-health.py --sessions` prints one line per project
  with no live session, and leaves that worktree out of the live sessions it lists.
- Each pass of the ruling timer ends with `scripts/dev/fanout_lib/coordinators.py:report`.
  It pages the operator through `fanout-alert@fanout-coordinator-<worktree>:no-coordinator`
  when a project with no live session also holds a waiting batch. No session polls.

The page is sent on the second pass in a row that reads the project so, and once. A desktop
session's process restarts mid-session, so one pass with no process in the worktree is not
a death. The timer forgets the project when a pass reads it live or with nothing waiting,
so a later death pages again
(`scripts/dev/tests/fanout/test_fanout_coordinators.py::test_a_project_that_recovers_and_is_orphaned_again_pages_again`).

Three limits. Any process left in the worktree counts as a session, so a background wait
that outlived its session delays the page until it exits. A project with no waiting batch
is printed and never paged. The read covers daniel-box's worktrees and the run manifests
of the user who runs the lander, which is where every coordinator runs.

### Known limits of the coordinator tree

- **Some paths are covered by tests alone.** No real launch has been refused by the cross-run
  file gate, and no landing has parked on a real `DEPLOY_HOLD`.
- **The restart drill covered one case: a cooperative stop while a batch was running.** A crash,
  a parked batch and a landing in flight were not covered.
- **The `no-coordinator` page has not been seen for a sub-coordinator that crashed.** It was sent
  for two real projects, on 2026-12-13 and 2026-12-27. A process left in a project's worktree
  delays the page for as long as it runs.
- **A project lives as long as its sub-coordinator's branch.** `reap` closes only a
  milestone with nothing open, so a dead sub-coordinator's backlog stays filed, and
  reserved, until the sub-coordinator restarts or the root ends the project with
  `milestone close --worktree <branch>`.
- **A claim that predates the reservation stands.** An issue another branch claimed before
  the project filed it, or before this rule landed, stays with that branch until it
  releases.
- **A project's backlog cannot include an issue another open milestone holds**, until the
  session that holds it releases the issue.
- **The refill pause under `DEPLOY_HOLD` is a skill rule.** `launch` does not check it.
- **The pool wait ends only on a pool issue it has not read before.** It reads the 100
  newest open issues, and a pool issue already read stays in its baseline. An issue whose
  blocker closes, whose date passes or whose claim is released does not end it. The
  coordinator finds such an issue at its next refill read of `next --milestone none`.
- **Several coordinators woken by one pool issue each triage it.** Only the first launch
  claims it, and the others print `dropped #<n>`.
- **A coordinator runs on daniel-box only.** The code on daniel-server reads that host's own
  manifest directory, so a coordinator started there would share no lock and no gate with the
  tree.
- **The cross-run file gate has the limits its own section lists** (*One launch at a time,
  and files held across runs*), and an issue that sets a secret without citing its file
  passes the gate.
- **The root's view can go stale.** The app holds recaps after many wake-ups in a row with
  no operator message. Whether that happens in a coordinator tree is unverified.

## Why it works this way

### Decisions, with their dates

- **2026-09.** A batch's hooks run from its own checkout through `$CLAUDE_PROJECT_DIR`, so
  `launch` does not fast-forward a host's primary checkout. When hooks were named by a path into
  that checkout, about 2,100 Bash calls on daniel-server ran with no Bash guard.
- **2026-11-15.** A project is a milestone, narrowed on 2026-11-19 to the sub-coordinator's
  session milestone in its project form. A sub-coordinator lands and re-lands the PRs of its own
  runs without asking, inside root `CLAUDE.md`'s *When to wait*. One approval covers one
  milestone plus the grouping rules, and refills stay inside that milestone. A root status
  command waits until a real run shows the root needs more than recaps.
- **2026-11-19.** An open project reserves its backlog, because an orchestrator outside the tree
  claimed an issue 42 minutes after a project filed it. The way out is `milestone remove`, not a
  `claim` flag.
- **2026-11-19.** A batch holds its files while its unit is active or its PR is open. Holding
  them until `clean` would refuse launches on files nobody is editing.
- **2026-11-20.** A landing does not run its caller's landing code, because a coordinator's locked
  worktree never follows master (`docs/deploy/landing/landing.md`, *Every landing runs from its own
  checkout of `origin/master`*).
- **2026-11-20.** Telling the root to start a project is the launch approval. The brief quotes the
  operator's words that named the project, so a reader can check them. A brief with no quoted
  words, a project the root chose itself, or grouping rules wider than the standing ones still
  stops at the gate in the sub-coordinator's chat. Dropping the review phase,
  `--allow-shared-file` and an issue from outside the project's milestone are never covered. The
  `coordinate` skill's *Approval* section holds the rule and the standing grouping rules.
- **2026-11-20.** The root archives a session, without asking, in the turn that verifies its
  result: it reads the landing verdict, sees the issue closed or ends the project. A session
  stays open while another live session uses its worktree, while a landing or a background wait
  runs in it, or when the app refuses the archive. A sub-coordinator starts no sessions.
- **2026-11-22.** No cap limits how many batches a sub-coordinator runs. It runs as many as
  `launch` accepts, and sequences one only where a rule requires it
  (`.claude/skills/coordinate/SKILL.md`, step 5).
- **2026-12-11.** A sub-coordinator refills from the pool of unassigned issues without a prompt:
    - A project takes the pool once its milestone has no free issue, a themed project included.
      The first claim wins, because `launch` runs one at a time, a claim is read back, and the
      winning claim files the issue in the winner's project. No project owns the pool.
    - A pool issue that is `solo_only`, cites a file under `secrets/`, or needs
      `--allow-shared-file` still goes to the operator. The root offers a
      solo-only issue as a session.
    - The milestone wait also watches the pool, by the set of pool issues it has read, free or
      not. So an issue a closed milestone returns to the pool ends the wait too.
    - A root message that quotes the operator's answer exactly carries the approval.
    - A sub-coordinator fast-forwards its locked worktree before each launch.
    - A background wait takes `--budget 10800`.
- **2026-12-17.** A project admits the batches its own branch launches in another repo, through
  `claim --launched-by`. A dotfiles batch claims under its own branch, so the project would
  otherwise refuse its own batches.
- **2026-12-24.** No project pauses for another project's serial PR, because `promote` deploys
  that PR's commit alone and other PRs keep merging (`docs/deploy/landing/landing.md`, *Rules
  that refuse a merge*).

The log of the first two-project run is in
[the archive](../../archive/coordinator-first-two-project-run.md).
