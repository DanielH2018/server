---
name: land-after-merge
description: Merge a PR and follow it through to a verified deploy with `land.sh`. Use when a PR is ready to merge, has just merged, or when you need the exact merge → CI-wait → promotion → verify sequence. Covers what `land.sh` does, its VERDICT line, and why hand-polling CI and hand-merging are wrong here.
allowed-tools: Bash, Read, Grep, Glob
---

The procedure `CLAUDE.md` → *After a PR Merges — Pull, Deploy, Verify* points at. That section
owns the two things that must stay resident — the standing directive that a merge is followed
through without asking, and the *When to wait* list. This skill owns the invocation.
[`docs/deploy/landing/landing.md`](../../../docs/deploy/landing/landing.md) says how each wait works.

## The invocation

One command. Do not write the redirect and do not poll CI.

```bash
./scripts/deploy_tools/land.sh --pr <n> --arm-merge --await-merge --detach && cc-wait land <n>
```

It merges the PR directly once its CI is green, waits for master CI on the merge
commit, waits on the promotion that applies it, gates the health, and prints the landing's
`VERDICT:` line. `--detach` names its own logfile, forks into it and returns. `cc-wait land <n>`
is the wait: it prints the landing's `VERDICT:` line and exits with the landing's own code.
`land.sh` arms no PR for GitHub's auto-merge. Its direct merge is pinned to the head SHA it
checked, which auto-merge cannot do (`docs/deploy/landing/landing.md` has the detail).

**Do not arm auto-merge.** Ruleset 27167149 lets only the admin role and Renovate update
master, and GitHub's auto-merge applies no bypass, so `gh pr merge --auto` leaves the PR
`BLOCKED` from either account. `land.sh` merges as the operator, which the bypass covers.

**Every landing runs on daniel-box.** `land.sh` on daniel-server starts the landing there and
copies its log and exit code back, so the command, `cc-wait land <n>` and the verdict are the same
on either host. The landing goes on when the copy is killed outright or loses its network, and a
SIGTERM to the copy stops it (`docs/deploy/landing/landing.md`, *Every landing runs on daniel-box*).

Messages about the landing turn, a draft or a batch are normal waits, not faults.

`cc-wait` waits at most 570s per run. Exit 75 means the landing is still running: re-run only
`cc-wait land <n>`, never `land.sh`. A second `land.sh` for a PR whose landing is live ends
`refused` with exit 75 and `cause=landing-live`, and its verdict prints the `cc-wait land <n>
--log <log>` command that waits on the live landing and the host to run it on: run that. State `gave-up` (exit 3)
is `land.sh`'s own give-up, a resume point for the whole command. State `deferred` (exit 4) is
not: a host's updater applies its package, so there is nothing to re-run. Where a task notification can
wake the session, run the command with `run_in_background: true`. A headless `claude -p` agent
cannot be woken once its turn ends, so it runs the command in the foreground with
`timeout: 600000` and does not end its turn on it.

**To read a verdict after the wait, run `probe.py landing-verdicts <n>`**, never a grep of a
task's output file. Every landing records its `VERDICT:` line as it exits, on the host it ran
on, which is daniel-box unless daniel-box was down. The record outlives the session. The probe reads daniel-box's record and
daniel-server's in one call, and each row names the host that recorded it. Exit 1 means
neither host has a record. Exit 75 with a `note:` line means one host did not answer: that is
no answer, so run it again.

`land.sh --help` prints the flags, the exit codes and the verdicts. `homelab-checkout-sync`
pulls all of master, not just your commit, so a `--tags` override names your own services only.

```bash
./scripts/deploy_tools/land.sh --pr <n> --tags sonarr,radarr ...   # gate these beside the changed set
```

**Without `--detach`, run it under `runlog`.** A backgrounded Bash call hands the script a
non-blocking pipe, and a Python write that finds it full raises `BlockingIOError`. `runlog land<n> -- ./scripts/deploy_tools/land.sh --pr <n> …` gives it blocking
stdio and writes the output to a log in the session's own directory, whose path it prints
first. Then wait with `cc-wait file <log> --match '^VERDICT:' --fail '^Traceback'` and **do
not end your turn** on the landing.

## Two command shapes the classifier refuses, and what to write instead

Both are about the command's TEXT, not what it does. Keep prose out of the command string.

**Open the PR as a draft, with `--fill` and a body file.** `gh pr create --title "…"` is refused
whenever the title carries `git`, `cd`, `worktree`, `write` or a construct the containment check
cannot parse, and a title here routinely names one. `--fill` takes the title from the commit, and
gh lets `--body-file` override the body it would fill. Write the file to
`.github/pull_request_template.md`'s sections first: `block-footguns` denies a create or edit
whose body skips one of its `## ` headings, and a bare `--fill` with it.

```bash
gh pr create --draft --fill --body-file <path>   # title from the commit, body from the file
```

`--draft` is what lets the landing share a CI run. `ci.yml` runs no job on a draft, and
`land.sh` marks the draft ready or tests it with the other drafts in line. A PR opened ready
spends a full run at every push. Once it is green, its landing converts it back to draft and
updates its branch when master has moved, so it then joins the line. A landing that ends
`pr-ci-red` converts the PR back to draft, so push the fix and run `land.sh` again: the push alone
starts no CI run. Do not mark the draft ready yourself. When a PR has to show a CI result before anyone lands it, such as one waiting on
the operator's review, `gh pr ready <n>` starts its run.

**A body's only closing keyword must be its own `Closes #N` line.** `--arm-merge` refuses
otherwise and prints the offending line, because GitHub closes an issue named after
`close`/`fixes`/`resolved` however the sentence reads. Reword to `Filed for later: #N` with
`gh pr edit <n> --body-file`, then re-run the same landing command — the arm is idempotent.

**After a squash merge, reset the branch before any follow-up commit.** Run
`cd <your worktree> && git fetch origin && git reset --hard origin/master`, then commit the
follow-up work. A plain push from the old branch recreates the deleted remote branch with the
pre-squash commits, so the follow-up PR opens CONFLICTING and GitHub runs no checks on it.

## Reading the verdict

`cc-wait land <n>` ends with the verdict, then `To do:` and one sentence, then the `next=` word. Do
what the sentence says. [`docs/deploy/landing/landing.md`](../../../docs/deploy/landing/landing.md)
lists the sentence for every verdict and cause, and says how each wait works.

- **A settled landing still owes a check.** Run the one the verdict names after `check owed:`, which
  is the PR body's `Check after the deploy:` line. With none named, exercise the thing you changed.
- **A set `DEPLOY_HOLD` stops the landing.** When the PR is the fix for a
  `<commit> failed=<names>` hold, add `--clear-deploy-hold` to the command: the landing checks the
  hold, clears it and says so on the verdict, which you report to the operator
  ([Clearing a hold](../../../docs/deploy/flux-deploy-plane.md#clearing-a-hold)). Otherwise stop and
  name the hold.
- **A landing that ended before the merge or the promotion re-runs safely.** `land.sh` deploys
  nothing itself: `promote` and Flux do. Keep every flag, `--clear-deploy-hold` included.
- **To find why CI went red,** run `ghread run failures --pr <n>` or `ghread run failures <run-id>`.
  It prints each failed job's test IDs and error lines in about 1 KB, where
  `ghread run logs --failed` prints 40 KB to 380 KB.
- **If the task comes back "stopped because the system is running low on memory", the landing was
  reaped, not failed.** Re-run the same command.

## Before you start, and when to stop

Read `CLAUDE.md` → *After a PR Merges* for the *When to wait* list. It stays resident there
deliberately: it changes default behaviour, so it has to be loaded whether or not this skill is.
