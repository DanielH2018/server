# Landing a merged PR

`land.sh` follows a merged PR through to a verified deploy in one invocation: arm the merge,
wait for master CI on the merge commit, wait on the promotion, gate the health, and
print a `VERDICT:` line. The `land-after-merge` skill carries the invocation and the verdict
decoder. This page carries the reasoning behind each rule, and the incident that put it there.

## The command line

`land.sh --pr <n> --arm-merge --await-merge --detach && cc-wait land <n>` is the whole landing.
`land.sh --help` prints the flags, the exit codes and the verdicts.

**`--detach` and `cc-wait land` replace three hand-written steps.** `land_lib/detach.py`
resolves `--since` and redirects the log, and its docstring explains why the child's exit code
is the authority rather than a grep for `VERDICT:`. `cc-wait`'s `land` source
(`scripts/deploy_tools/land_lib/land_probe.py`) does the waiting.

**A detach log is kept until the next reboot or 10 days, whichever comes first.** It sits in
`$CLAUDE_JOB_DIR/tmp`, or in `/tmp/homelab-landings-<user>` without one. A fan-out batch's logs
sit in that directory's `<checkout>-fanout-<batch>` subdirectory (`detach.batch_log_path`), which
`place clean` does not remove. `<checkout>` is the repo checkout's directory name, because batch
ids collide across repos. The launch creates the directory with mode 0700, and renames an
earlier batch's directory of the same name to `<dir>.<UTC stamp>` rather than deleting it.
`detach.batch_log_dir` refuses a directory that is a symlink, not a directory, or owned by
another user.

- **The bound.** No repo code prunes the logs. The distro's `q /tmp 1777 root root 10d` rule in
  `/usr/lib/tmpfiles.d/tmp.conf` removes a file 10 days after its newest access, change or
  modification, and `systemd-tmpfiles-clean.timer` applies it once a day. `/tmp` is a tmpfs on
  both Claude hosts, and the weekly reboot empties it, so a log lives about 7 days at most. A
  `status` read refreshes the access time, so a batch that is still being read keeps its log.
- **Why a week is enough.** `status`, `resume` and the stop hook read a batch's log within the
  batch's own life. #9667's queue-wait measure (`probe.py queue-wait`) reads the Landings ledger
  in Loki, not these logs, so the logs are a cross-check on the `merged after` line.
- **Size.** On daniel-box, 412 logs total 1.41 MB, with a median of 3.1 KB and a maximum of
  12.3 KB.
- **`LAND_LOG_ROOT`** replaces the per-user directory for every path above, `default_log_dir`
  included. It is a test seam. `hosts/components/deploy-ui/files/deploy_ui.py` ignores it and
  reads `/tmp/homelab-landings-<user>`.

`scripts/deploy_tools/tests/land_merge/test_land_detach.py` runs the age rule over a planted
batch directory.

**`cc-wait` waits at most 570s, which fits a foreground Bash call.** It then exits 75 with the
command that resumes the wait. Re-run that command, never `land.sh`: a live landing of the PR
refuses a second one (*One landing of a PR at a time*). The predecessor, `--await-verdict`, waited up to 1200s, past the 600s foreground limit,
so the harness moved it to the background, where fan-out `claude -p` agents never woke.

**`--since` is the PRE-merge tip.** It bounds the range the truncated-list fallback derives tags
from, so `--detach` resolves it before the arm. Reading it afterwards would capture the tip that
includes this PR and derive nothing.

**A landing refuses when its own checkout is older than master's landing code.** `land.sh`
runs `land.py` from the checkout it lives in, so a worktree branched before a master change to
a reader runs that older reader against the merge commit. On 2026-11-09 such a reader read the
#7767 merge commit as declaring no k8s tags (#7820). The comparison covers every module the
landing has loaded from its checkout, and every module those import, function bodies included.
With `--arm-merge --await-merge`, the landing first compares them with `origin/master` before
it merges anything (#7830). After resolving the merge commit, step 1 compares them with the
merge commit's first parent, which leaves the PR's own changes out.

**A re-land also compares the commits master took after the merge** (#12856). A re-land is a
landing that finds its PR merged when it starts. On 2026-12-11 a re-land of
[#11979](https://github.com/DanielH2018/server/pull/11979) waited on daniel-pi again, because
its checkout lacked the landing fix of
[#12003](https://github.com/DanielH2018/server/pull/12003), which merged after #11979. A
landing that merges the PR itself skips this comparison, and so does one a fresh checkout runs.

**After the merge, a stale checkout hands the grading to a fresh one without asking** (#8679).
Step 1 then runs `land.sh --pr <n> --since <pre-merge>` from a fresh checkout of
`origin/master`. That landing prints the `VERDICT:` line and records the verdict, and the
stale landing records nothing. On 2026-11-14 three of one session's four landings ended
`refused` here with the PR merged, and each `--fresh` re-run waited on master CI a second time.
The caller's answer to that refusal was always the same command, so the landing runs it.
`land_lib/classify.py:refuse_stale_code` has the rule. It still ends `refused` under a lander
unit, and when git could not make the comparison.

**Before the merge, a stale checkout re-runs the landing from a fresh one without asking**
(#9431). The landing runs its own arguments from a fresh checkout of `origin/master`, and
that landing merges the PR, prints the `LAND-RESULT:` and `VERDICT:` lines and records the
verdict. The stale landing merges nothing and records nothing. It prints one `land:` line
that names the stale modules and says the landing re-runs.

This reverses the ruling of #7933. That ruling read: "Before the merge the landing still
refuses rather than re-running on its own, so a landing merges only from the release it
ships with unless the caller asks." The landing ended `refused` and named `--fresh` as the
re-run. The operator reversed it on 2026-11-20. A session's worktree does not follow master,
and master moved every few minutes. In the coordinator-tree run of 2026-11-19 and
2026-11-20, every landing started from a worktree paid one refused attempt per PR, the
landings of [#9373](https://github.com/DanielH2018/server/pull/9373) and
[#9386](https://github.com/DanielH2018/server/pull/9386) among them. The caller's answer was
always the same command with `--fresh`, which is the measurement that reversed the
post-merge refusal. `land_lib/classify.py:refuse_stale_code_before_merge` has the rule and
the `DECIDED:` marker.

Three landings still end `refused` before the merge, with nothing merged:

- **A lander unit's landing.** The unit runs a fixed command line, and its caller cannot
  pass `--fresh`. The refusal names the re-run that caller can make: the same command, once
  `homelab-checkout-sync` has fast-forwarded the primary, which it does every 10 minutes.
  This refusal carries the cause `checkout-behind`, and the unattended Renovate agent makes that
  re-run itself. The refusal after the merge names the same re-run and carries no cause.
- **A landing that a fresh checkout runs.** Master's landing code moved again between the
  checkout and the check. The landing does not re-run a second time, so no landing loops.
  The refusal names the re-run: the same `land.sh` command.
- **A landing whose comparison git could not make.** The refusal names `--fresh`.

**How the re-run meets the other parts of a landing.**

- **`--fresh`.** With the flag, `land.sh` fetches `origin/master` in the primary and adds a
  detached worktree of it under `~/.cache/homelab/land-fresh/` (`fresh.checkouts_root`).
  It runs that checkout's `land.sh` with the same arguments, then removes the worktree, on
  SIGTERM too. A SIGTERM goes on to the checkout's landing first, and the worktree is
  removed once that landing has ended, so it keeps no landing turn behind. Once the checkout's
  landing runs, only that landing writes the PR's verdict, state record and annotation, because
  the landing that started it cannot tell whether the PR merged. A stopped landing
  records the exit code 128 plus the signal's number and a `land: stopped by` line
  (`detach.until_stopped`). The worktree is not under `/tmp`, because on daniel-box `/tmp` is a tmpfs
  and each 353 MB checkout held RAM. A landing killed outright leaves its worktree behind,
  and the next fresh landing removes every worktree whose `flock` no process holds. The
  re-run before the merge, the hand-off after it
  and a handed-over turn all use these mechanics (`land_lib/fresh.py`). The flag skips the
  comparison and is never needed for it. A checkout made by hand went stale again within
  minutes when master moved, and the `git -C <primary> worktree add` that made it is a
  command a worktree-isolated session's guard refuses.
- **`--detach`.** The fork runs the stale landing, and the fresh checkout's landing is a
  child of the fork with the fork's stdout and stderr. The caller has one log and one
  `cc-wait land <n>` target, and the fork records the child's exit code. The checkout lives
  until the landing ends.
- **The PR lock.** The stale landing holds it until the fresh checkout's landing ends. That
  landing reads `LAND_PR_LOCK_HELD` and takes no lock, so it is not refused as a second
  landing. A landing of the PR started anywhere else is still refused, `cause=landing-live`.
  When the stale landing holds the lock over ssh, the fresh checkout's landing inherits the
  session's stdin pipe (`LAND_PR_LOCK_FD`). Before its merge, it reads whether that session
  ended and takes the lock again, as any landing does (`pr_lock.keep`). Under `--detach` it
  also inherits the log's path (`LAND_PR_LOCK_LOG`), so the record it writes then names that
  log, and a refused landing of the PR prints the `cc-wait land <n> --log <path>` command.
- **The landing turn, the slots and the serial lock.** The comparison runs before the
  landing asks for the turn, stands in the line or takes a slot, so the stale landing holds
  none of them and loses no place. The fresh checkout's landing takes each as any landing
  does.

**Without `--detach`, redirect stdout and stderr to a file yourself.** A backgrounded Bash call
hands the script a non-blocking pipe. A Python write that finds such a pipe full raises
`BlockingIOError` and drops the line. `land.py` clears the flag on its own descriptors, but
another holder of the same pipe can set it again, and only a file of its own cannot.

**Do not end your turn on a backgrounded landing.** A backgrounded Bash call whose output is
redirected to a file is not a harness-tracked child, so nothing wakes the session when it exits
(issue #1291).

**A task that comes back "stopped because the system is running low on memory" was reaped, not
failed.** Claude Code kills every running backgrounded Bash task on a Node `memoryPressure`
event. The kill arrives as a task notification rather than an error in the logfile, so the
session reads clean while the PR has merged and nothing followed it through. Re-running the same
command is the fix: it is idempotent, and a PR already `MERGED` is left alone. On `daniel-box`
the host unit turns the reaper off (`CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1` in
`hosts/components/claude-code/templates/claude-rc.service.j2`), so only a session started some other
way meets it.

### The landing slots

**At most 6 landings poll GitHub between their merge and their verdict.** After its step 1,
each landing takes one of 6 landing slots and holds it through the master CI wait, the
promotion, the hosts and the health gate. Before the merge the landing turn bounds the
polling, because only its holder polls its PR's CI. A landing that step 1 ends takes no slot:
a docs-only PR, or one whose grading moves to a fresh checkout. `land_lib/slots.py` owns
the slots.

- A slot is a lock file in `/run/lock` on daniel-box, locked the way the turn is. A landing
  on daniel-server holds one over ssh. A landing that dies frees its slot.
- Before each step past its merge, a landing reads whether the ssh session that held its slot
  has ended. When it has, the landing waits for a slot again (`slots.held`).
  `lslocks | grep homelab-land-slot` on daniel-box lists the holders by pid.
- The count drops to 1 while the core quota has fewer than 1500 calls left and resets more
  than 15 minutes away.
- When daniel-box does not answer, a landing takes one of 3 slots on its own host instead.
- A landing waits for a slot only as long as its two merge budgets leave, which is what the
  lander units' `LAND_DEADLINE` counts. Then it goes on without one. The log reads `took a
  landing slot after <N>s`, or names why it went on without one.

### One landing of a PR at a time

**`land.sh` refuses a second landing of a PR while one is live.** A landing takes the PR's
lock before it forks or merges, and holds it until its process ends. The lock is
`/run/lock/homelab-land-pr-<n>.lock` on daniel-box, beside the turn. A landing on
daniel-server holds it through an ssh session, so the rule covers both hosts and every user.
`land_lib/pr_lock.py` owns it.

- A second `land.sh --pr <n>` ends `VERDICT: refused` with exit 75. It merges nothing, takes
  no place in the line and writes no log. Its `LAND-RESULT:` line carries
  `cause=landing-live`, which is what a program reads.
- The verdict names the live landing's host, pid, user and log, and the command that waits
  on it: `cc-wait land <n> --log <its log>`. A landing run without `--detach` has no log, so
  the verdict says to re-run once its pid has ended.
- `--detach` takes the lock in the caller's process, and the detached landing inherits it.
  The caller therefore reads the refusal in the foreground, and a chained
  `&& cc-wait land <n>` does not run. Exit 75 is the code every other "nothing merged;
  re-run safely" refusal uses. It is also the code after which a caller re-runs the command
  the output prints, which here is the wait on the live landing.
- The lock ends with its landing's process, so a landing that died, gave up or was refused
  blocks no re-run. The lock file stays, holds the last landing's record and refuses
  nothing. /run/lock is a tmpfs, so a reboot removes it.
- A landing that hands its grading or its turn to a fresh checkout (`land_lib/fresh.py`)
  keeps the lock, and the checkout's landing takes none. That landing cannot read whether
  the lock was lost ([#10915](https://github.com/DanielH2018/server/issues/10915)).
- The lock is not a safety gate. A landing that cannot reach daniel-box or open the file
  goes on without it. A lock held over ssh ends when its ssh session does.
- Just before its merge, a landing reads whether the ssh session that held its PR lock has
  ended, and takes the lock again (`pr_lock.keep`). When another landing of the PR took the
  lock in between, it ends `VERDICT: refused` with `cause=landing-live` and merges nothing.
- Under `LAND_HANDOFF_UNIT` the lander unit's `land.sh` takes the lock, not the caller's.
  The caller reports the unit's `refused` as its own.
- A refused start writes no annotation and no verdict record, because the live landing
  writes the PR's. The fan-out server lander logs it as `another landing has it`, and a
  review batch ends `parked` without resuming its agent
  (`scripts/dev/fanout_lib/land_result.py:another_has_it`).

`detach.log_path` creates each log by its own name, and waits for the next second when the
name is taken. Two landings that go on without the lock therefore still write two logs.

### Rules that refuse a merge

**Three rules bar a merge inside the landing turn.** A landing checks them when a draft
takes the turn, before its CI run, and again just before the merge. A bar a wait can clear
is waited out first, as the bullets below say. A refused landing exits 75 with
`VERDICT: refused` and merges nothing; re-run the same command once the rule clears.
`queue_machine.schedule` owns the rules, as one pure function. `slots._ask` reads what it
asks for and takes the serial lock when it says to, and each read that fails bars nothing.

- A PR that changes a k8s role, and every serial PR, is refused while `DEPLOY_HOLD` reads
  anything but `none`.
- A serial PR is refused while another landing holds a slot, and waits while another landing
  holds the serial lock, as the bullet on the serial lock's wait says. Otherwise, once it
  stops yielding the turn to the line, it takes the
  serial lock, `/run/lock/homelab-land-serial.lock` on daniel-box, and keeps it
  until its process ends, so every other PR waits meanwhile. `live_limit.kind` decides
  which PR is serial. A serial PR changes the `longhorn` or `metallb` role, which hold the
  forward-only pins, the `flux` role, the cluster-vars file, or a path in
  `promote_lib/serial.py:SERIAL_PATHS`.
- `SERIAL_PATHS` holds `k8s/services.yml`, the service list. Every tag promotes with
  the bundle that list declares. One crashlooping new service fails the whole promotion and
  sets `DEPLOY_HOLD`, which reports `deploy-failed` to every landing that shared it. So
  every edit to the file lands alone, a field change on one service included: the operator
  accepted that cost on 2026-11-19 in place of a rule that reads the diff. A refusal names
  what a serial PR changes from `live_limit.SERIAL_WHAT`.
- A landing that takes the serial lock writes its PR number into
  `/run/lock/homelab-land-serial.holder` beside it. `serial_lock.serial_landing` reads the
  lock and that number without taking the lock. `probe.py landing` names a live serial
  landing in its text view and marks its run `(serial)`, but it does not count it as a
  blocker, and `cc-wait landing-clear` does not read the lock. The number is trusted only
  while that PR's own lock is held, because the file outlives the landing that wrote it. A
  holder that could not write its number reads as `a serial landing is live`, with no PR.
  From 2026-11-20 to 2026-11-23 both tools counted a live serial landing as a blocker, after
  a coordinator re-landed two parked PRs while
  [#9418](https://github.com/DanielH2018/server/pull/9418) held the lock
  ([#9434](https://github.com/DanielH2018/server/issues/9434)). Once every landing waited in
  line behind the serial lock instead of refusing
  ([#10010](https://github.com/DanielH2018/server/issues/10010)), a re-land under it costs
  nothing, so the blocker only stopped sessions before a `land.sh` that would have waited
  itself ([#10031](https://github.com/DanielH2018/server/issues/10031)).
- The cost was first measured on 2026-11-20, when two PRs that change the file landed in
  a row. [#9386](https://github.com/DanielH2018/server/pull/9386) merged at 00:05 UTC and
  ended `settled` at 00:29. [#9418](https://github.com/DanielH2018/server/pull/9418)
  merged 15 seconds later and ended `settled` at 01:01. Every other k8s landing was
  refused for between 55 and 84 minutes. The lower bound runs from the first recorded
  refusal, at 00:06, to #9418's verdict. The upper bound runs from 23:37 on 2026-11-19,
  when #9386's previous landing ended, because no log kept the time its last landing took
  the serial lock. Two PRs were refused in that span,
  [#9423](https://github.com/DanielH2018/server/pull/9423) and
  [#9424](https://github.com/DanielH2018/server/pull/9424), and they reached their
  verdicts 76 and 115 minutes after the refusal. The times are from each host's
  `landing-verdicts.jsonl` and GitHub's merge times. The measurement records what the
  2026-11-19 decision costs. It does not reopen the decision.
- A serial PR yields the landing turn while other landings stand in the line, before it
  takes the serial lock. It gives the turn back and waits until the line is empty, then
  asks for the turn again and reads the rules once more. Its log prints `yielding the
  landing turn to the landings in the line`. The wait ends once the landing's merge budgets
  leave one `merge_timeout`, the length the merge wait gets after the turn, and the PR then
  takes the turn whoever stands in the line. The rule reads only the places of drafts that
  have had no CI run, so it does not see a green ready head that waits for the turn, a
  landing that lands alone, a landing out of the turn for a wait, or a landing that runs as
  another UNIX user. A line that cannot be read yields nothing, and inside the no-promotion window a
  serial PR does not yield. The serial PR still lands alone and still drains, as the next
  bullet says. The operator ruled this on 2026-11-27
  ([#10284](https://github.com/DanielH2018/server/issues/10284),
  `scripts/deploy_tools/land_lib/core/queue_machine.py:DECIDED: 2026-11-27, the operator ruled that a serial PR yields`).
  On 2026-11-26 the waits behind serial landings totalled 6.3 hours across 17 waits.
- A serial PR that holds the turn waits for those landings instead of refusing. At the
  draft's turn its CI run starts anyway. Just before the merge it waits in the turn, up to
  `queue_machine.DRAIN_S`, for the landings past their merge to reach their verdicts. Its log prints
  `waiting in the landing turn for the landings past their merge to reach their verdicts`.
  No other landing merges while it holds the turn, so those landings only finish. The drain
  reads the landing slots, so it waits only for the landings that still hold one. A landing
  gives its slot up once `promote.py land-wait` reads its merge commit's `digests.json` and
  the changed set reads `homelab` alone, because it gates no tag. It waits on to its verdict
  without the slot, and still ends `deploy-failed` on a hold or a failed promotion. A
  landing whose changed set names a tag, or is not read yet, or is widened because a
  `digests.json` is missing or unreadable, keeps its slot, and the drain waits for it. The
  operator ruled this on 2026-11-28
  ([#10538](https://github.com/DanielH2018/server/issues/10538)). The rule inside the
  no-promotion window reads the slots too, so a landing that gave its slot up does not count
  there either. The wait
  ends when the bar clears, when a rule that waiting cannot clear starts to apply, or at the
  cap, and the last two refuse. On 2026-11-18, #9047, #9057 and #9059 were refused three or
  four times each under the rule without the wait, each time after up to 82 minutes in line.
  Inside the no-promotion window, under `DEPLOY_HOLD`, and in a landing that went on without
  the turn, a serial PR is still refused at once.
- A PR of documents and tests alone passes a live serial landing without waiting
  (`queue_state.Kind.QUIET`). It moves no bundle, so it waits on no promotion
  (`lib/path_kinds.py:moves_the_bundle`), and a promotion the serial landing fails cannot reach
  it. On 2026-11-26, 2 of the 15 landings that waited behind a serial landing were such PRs,
  and the waits behind serial landings that day totalled 6.3 hours.
- Every other PR waits in line while another landing holds the serial lock, instead of refusing.
  It gives the landing turn back for the wait, because the serial landing may need the turn
  again before its merge, and its log prints `waiting in line for the serial landing to
  end`. It asks for the turn again once the lock is free, and reads the rules once more in
  the turn. A ready head that master moved past meanwhile rejoins the line as a draft, as
  after a rate-limit wait. The wait runs until the landing's two merge budgets run out,
  which `LAND_DEADLINE` counts, then refuses. It is not capped at `queue_machine.DRAIN_S`, which
  measures merge to verdict: the serial lock is held from the serial draft's turn, through
  its CI run, its merge and its deploy. A draft waits before its run, so it spends no run beside
  the serial landing. Inside the no-promotion window the serial landing cannot reach its
  verdict, so a k8s PR there is still refused at once. On 2026-11-20, 20 of the day's 28
  `refused` verdicts came from landing under a live serial landing
  ([#10010](https://github.com/DanielH2018/server/issues/10010)). No holder of the turn reads
  the head of a landing that waits for the serial landing, so the wait reads its own PR's
  `mergeable` every `slots.CONFLICT_READ_S`, and two CONFLICTING reads in a row end it
  `merge-conflict` (`slots._conflict_reads`). On 2026-11-26, 6 of the 15 landings that waited
  behind a serial landing ended `merge-conflict`, each only once it took the turn again
  ([#10281](https://github.com/DanielH2018/server/issues/10281)).
- A PR that changes a k8s role is refused inside the no-promotion window around the weekly
  reboot while another landing holds a slot, so one landing at a time waits out the window.

A batch leaves out a draft these rules bar, and inside the window it leaves out every k8s
draft, because the holder merges its members before any of them holds a slot. A serial PR
can still pass while another landing is between its merge and its step 1: only slots and
the serial lock are counted. When daniel-box does not answer, the serial lock is
on the landing's own host, as the slots are. The fan-out server lander starts a PR again on
its next run when its last landing ended this way, after every PR it has not started. A
lander unit has no retry, so the refusal pages through its unit.


### Exit codes and verdicts

A generated table lists the exit codes, and generated lists name the verdicts and causes. They
read `scripts/lib/exit_codes.py` and `scripts/deploy_tools/land_lib/outcome.py`, so a verdict
added there appears here without an edit.

--8<-- "assets/generated/fragments/land-verdicts.md"

## Arming the merge, and the two command shapes the classifier refuses

**`--arm-merge` readies the merge inside the script.** A bare `gh pr merge` once sat on the
ask list (`Bash(gh pr merge:*)`), and an unattended session has nobody to answer that prompt, so
it timed out as a denial. Three attempts, three denials, on 2026-09-03 (issue #979). A plain
`gh pr merge` still asks. `land.sh --arm-merge` is not that command: its own text never
contains `gh pr merge`, so it reaches the classifier as the single script invocation the
worktree-containment check already accepts.

The arm is idempotent, so re-running after a `merge-conflict` or `merge-timeout` starts
cleanly. `--subject` overrides the squash commit's subject; the PR's own title is used
otherwise.

**`land.sh` merges every PR directly, never arming GitHub's auto-merge.** The direct merge is
pinned to the head SHA that `await_ci` read green and the landing policy checked. Auto-merge
merges whatever head is green when CI finishes. The arm path was removed in #4001, when the
agent branch fence still covered master and an armed PR sat `BLOCKED` because auto-merge never
applies a bypass (#3911).

**GitHub's auto-merge cannot merge to master.** Ruleset 27167149, created 2026-11-13, lets only
the admin role and Renovate update master. Auto-merge applies no bypass (github/docs#45265),
so a PR armed with `gh pr merge --auto` sits `BLOCKED` from any account. `land.sh` merges as
the operator, whose admin role the bypass covers, and is the one merge path.

Nothing on an armed PR names the hold. PR #8270 was armed at 00:42 UTC on 2026-11-13, 42
minutes after the ruleset went live. At 01:22 it still read `mergeStateStatus: BLOCKED` with
`autoMergeRequest: SQUASH` and every required check green. `land.sh --fresh` then
merged it directly. The same `BLOCKED` shows on every open PR into master, armed or not.

The ruleset's creation time is what separates a held arm from one that merges. The PR timelines
show it (#8294). Before 00:00:45 UTC on 2026-11-13, an armed PR merged within minutes: #8078
merged 4 minutes after its arm on 2026-11-12. After that time, #8271 waited 36 minutes and
#8368 waited 6 hours, each until a session merged it. The master CI gate's `pull_request` rule carried
`require_extra_approval_for_unattributed_changes: true` through both periods. Its history shows
the flag set since at least 2026-10-11, so that flag is not the hold.

`--arm-merge` refuses a `CHANGES_REQUESTED` PR before any merge call, because someone asked for
it to change. `--await-merge` merges the PR through the REST merge endpoint on the first poll
where `await_ci` reads its head green, pinned to that head SHA. The master CI gate still refuses
the call until its checks pass. A refused merge is printed once and the wait continues, so a
merge GitHub keeps refusing ends at `merge-timeout`. The direct merge needs both flags in one
run: without `--await-merge` the arm dies, and `--await-merge` alone only polls.

**A rate-limit refusal of the head's own CI read backs the merge wait off** until the
quota frees, not one merge poll. The pause counts toward `merge_timeout`, and the wait
never sleeps past it (#8147).

**A landing reads its PR's file list before it asks for the landing turn.** That read waits
out a rate limit while the landing holds no turn. The turn's rules reuse it, and read the list
again only for a head that moved after it.

**A landing gives the landing turn back while it waits out a rate limit**, so the landings
behind it do not wait out the same limit
(`scripts/deploy_tools/land_lib/landing.py:Landing.without_turn`). Its log prints `gave the
landing turn back to wait out GitHub's rate limit`. The wait that a refused merge starts names
the quota and its seconds: `to wait up to 600s for GitHub's core quota to reset`. The state record's
`reason` carries the same words while the landing is in `yielded`. Once the wait ends, it asks for the turn
again before the work that waited goes on, so no branch update, ready flip, batch or merge
runs without the turn. An ask that times out goes on without the turn, as any landing's
does. Master may have moved during the wait, so before the merge a head
that master moved past gives the turn back and rejoins the line as a draft. A batch
member's rate-limit wait gives the holder's turn back too, and ends the batch: while it forms,
the holder lands its PR alone, and while it merges, that member and the ones after it land
alone. A holder that cannot take the turn back after its own wait ends its batch the same way
(`scripts/deploy_tools/land_lib/batch_members.py:_wait_without_turn`).

**A rate-limit wait ends at the quota's reset**, not at the wait computed when the call
failed. It re-reads the quota every `RECHECK_S`
(`scripts/lib/gh_rate_limit.py:sleep_until_reset`). The landing's `gh` reads, its CI reads
and `await_ci` all wait this way.

**A landing takes the landing turn before it merges.** One landing at a time holds the turn,
across both hosts. A PR that has had no CI run gets its one run inside the turn, so the run
tests the master the merge lands on, and master's own run proves the tree and skips its
jobs. Every landing that merges its PR directly takes the turn.
[CI throughput](../ci/ci-throughput.md) has the measurements and the plan this is slice B2 of.

- A landing asks for the turn when it can use it, and prints `waiting for the landing turn`
  once while it stands in line. A head that has had no CI run that ran jobs asks before
  that run. Any other head asks on the first poll that reads it green. No landing holds the
  turn while a run that started before it finishes, because every landing behind it would
  wait for that run too.
- With the turn, it updates the PR's branch from master when the head has had no CI run that
  ran jobs and master is ahead of it, waits for GitHub to show the new head, and only then
  marks a draft ready. GitHub builds the tree a pull-request run tests when the PR's branch
  is pushed, and a ready flip does not build it again, so the run the flip starts tests the
  master of the turn. Marked ready before the update, a draft got a run on its stale head,
  which the update's push cancelled after minutes on the runners.
- A landing whose wait for the turn ends without it updates the branch the same way before
  its ready flip (`merge._start_run`). The run then tests the master of that moment, not the
  master of the PR's last push, which can be up to `merge_timeout` older. Another landing can
  still move master during that run, and the stale-base check before the merge covers that
  case. The update costs one push. Without it, the run tests an old master, and the merge is
  refused whenever master changed one of the PR's paths.
- A landing that stood in line reads its PR again before it acts, because the PR may have
  moved or merged in the meantime.
- Every landing that waits for the turn stands in the line: a file named for its PR in
  `/run/lock/homelab-land-line` on daniel-box (`land_lib/line.py`). The file holds the
  landing's ticket, the time on daniel-box's clock when the landing first asked for the
  turn. A draft that has had no CI run also names the head it would test.
- The turn is served first come, first served. A landing tries the lock only when no fresh
  place ranks before it (`land_lib/core/queue_machine.py:order`), and its log
  prints `a landing that ranks before this one in the line goes first` while it defers. A
  landing keeps its ticket through a wait out of the turn.
- A single-task landing goes ahead of the bulk landings that asked less than an hour before
  it (`land_lib/core/queue_machine.py:BULK_BEHIND_NS`). A landing is bulk when its PR is a
  fan-out batch's, or comes from the branch that started its session milestone, and is not
  serial (`land_lib/lane.py`).
  The session of one task can then be closed out without waiting on a fan-out's line, and
  no coordinator has to step its own landings out for it. A bulk place is marked `@bulk`
  after its ticket. A single-task holder stacks no bulk draft, and a bulk holder stacks
  either kind. A waiter that dies stops
  deferring others once its place goes stale, after `line.FRESH_S`, 120 s. The `flock`
  stays the only mutual exclusion.
- The holder of the turn reads the line to test the drafts with its own, in the order the
  turn serves them, which is slice B3 of [CI throughput](../ci/ci-throughput.md). A landing whose place reads
  `merged` stops waiting, because the holder merged its PR. The line is no gate: a landing
  that cannot reach it waits for the turn without it.
- A landing that takes the turn with a draft tests the drafts in the line with its own in
  one CI run and merges them behind its own PR (`land_lib/batch.py`). `LAND_BATCH=0` turns
  that off for one landing. Its log names each PR it stacks, each one it leaves out with
  the reason, and each merge. A landing whose PR another landing merged this way prints
  `the landing that holds the turn merged PR #N with its own` and goes on to the deploy.
  A batch that is not green is split by its holder's own run. When that run is red too,
  the holder prints `PR #N's own run is red too, so ... go back to the line`, and the other
  drafts wait in the line for the next holder to stack. Otherwise each of them prints `a
  batch that tested PR #N was not green; it lands alone`, leaves the line and gets a run of
  its own.
- One waiting draft at a time starts its batch's run before its turn, under the `next`
  grant (`land_lib/core/queue_machine.py:schedule`, `land_lib/next_grant.py`). The holder
  of the turn writes the commit its run tests beside the line, and the oldest draft outside
  the holder's batch stacks its own batch on that commit, while the run fits under GitHub's
  20-job cap. Its log prints `holding the next grant: started the run of #N ... before the
  turn`. It merges nothing until it holds the turn. Then it prints `keeping the run` when
  master holds the tree the run was stacked on, and merges its batch. Otherwise it prints
  `the run PR #N started before its turn stands for nothing: ...; cancelling the run, and
  the batch is stacked again`, and forms its batch on master as any holder does. When the holder's batch turns
  red first, the waiting draft prints `... stands for nothing: the landing that holds the
  turn tests <commit>, not <commit>; cancelling the run and giving the next grant up` on
  its next poll, before its turn. `LAND_BATCH=0` turns this off
  with batches. To see who holds the grant, read
  `/run/lock/homelab-land-line/tip.<uid>` and `/proc/locks` on daniel-box; the deploy UI
  does not show it ([#10743](https://github.com/DanielH2018/server/issues/10743)).
- A draft that waits in line runs no tests on daniel-box. A trial from 2026-12-04 to
  2026-12-24 did that, and it flagged about 5% of the landings that failed in CI
  (`docs/deploy/landing/landing-architecture.md`, *Tried and removed: a waiting draft's tests
  on daniel-box*).
- A holder tells a draft in the line that it conflicts with master. A draft that GitHub
  reads as `CONFLICTING`, or that does not stack and then does not merge onto master by
  itself on a throwaway branch, gets `conflict` in its place (`batch_stack._stack`). Its landing
  ends `merge-conflict` on its next poll, instead of waiting out the line to learn it at
  its turn. On 2026-11-26 PR 10235 conflicted from 14:53, one minute before its landing
  started, and waited until 17:23 to learn it. GitHub's `mergeable` alone did not read
  `CONFLICTING` for it when a holder checked at 15:24, so the holder also tries the merge.
- A holder whose landing code is older than master's, found when it forms its batch, hands
  the turn to a landing of its PR from a fresh checkout of origin/master (`turn.HandOver`).
  Its log prints `land: this landing holds the landing turn, and its landing code is older
  than master's: ...`. The new landing's log follows in the same file, starting with `took over
  the landing turn from the landing that handed it to this checkout`. That landing inherits
  the lock, so the turn passes to it with no gap. It forms the batch, prints the
  `VERDICT:` line and records the verdict. A turn held over ssh, a lander unit's turn and a
  turn already handed over are not handed on: that holder prints `no batch: ... its
  landing code is older than master's` and lands its PR alone.
- A PR lands on the fewest runs when it is opened as a draft. A draft's pushes start no
  job, so its one full run is its batch's, shared with up to three other PRs, and master's
  run after its merge skips. A PR opened ready has a run of its own at every push. The
  operator ruled on 2026-11-14 that sessions and the fan-out open their PRs as drafts (D9 in
  [CI throughput](../ci/ci-throughput.md)).
- A head with a run that ran jobs keeps it, finished or not. Once it is green, a landing
  that has not yet asked for the turn compares the master that run tested with master's tip
  (`stale_base.rejoin_line`). When master has moved, the landing converts the PR to draft and
  updates its branch, prints `converted it to draft and updated its branch`, and stands the
  new head in the line as a draft. A holder can then stack it, and its own turn gives it one
  run on the master its merge lands on. Merged as it stood, it made a tree no run tested,
  and master's run swept in full: 16 of 26 master runs on 2026-11-14 did. A green ready head
  that master moved past while it waited for the turn rejoins the same way once it takes the
  turn: the landing gives the turn back, prints `gave the landing turn back to wait in the line
  as a draft`, and asks for it again as a draft (`merge.await_merge`).
- A head the update would void or cannot make is left as it stands: a head GitHub reads as
  conflicting, one the landing policy admitted on an approval, and one `LAND_REQUIRE_HEAD`
  names. A refused update marks the PR ready again.
- Before every direct merge, the landing compares the master that the head's green run tested
  with master's tip (`stale_base.refuse_stale_overlap`). A head that reaches the merge stale
  merges as it stands when master changed no path the PR changes, and master's own run tests
  it. When master did change one, the landing refuses the merge, because the merged tree was
  never tested. An approved head's refusal names a rebase and a new approval. Any other head's
  refusal names a re-run, whose first green poll updates the branch. The check covers every
  route to the merge. One route is an update GitHub refused: the run then tested the master of
  the PR's last push, not master's tip.
  It also covers a head this landing's own update made, when master moved again during its
  run. Only a head a landing batch tested is exempt (`stale_base.batch_tested`).
  An update that GitHub refuses does not stop the landing: the PR keeps the run
  the ready flip started. The exception is a refusal that names a merge conflict, which ends
  the landing `merge-conflict` at once, in the turn and when a ready head rejoins the line
  (`stale_base.refuse_conflict`). GitHub's merge follows no rename, so a PR that edits a
  file master moved conflicts here although a local `git merge` of the same commits is
  clean.
- The turn is a lock on one file on daniel-box. A landing there locks the file itself, and a
  landing on daniel-server holds the same lock through an ssh session that lasts as long as
  the landing.
- The turn ends when the merge wait does, whether the PR merged or the wait gave up. The lock
  ends with the landing's process, so a landing that dies gives it up: a holder killed with
  SIGKILL on daniel-server freed the lock on daniel-box within a second.
- A lock held over ssh also ends when daniel-server vanishes. sshd on daniel-box never probes a
  client, so a host that loses power or its network sends no close. The landing writes a
  heartbeat into the session every `turn.HEARTBEAT_S`, and the script on daniel-box frees the
  lock once three intervals pass without one. The turn, the landing slots, the serial lock and
  the PR lock (`pr_lock.py`) are held this way. A detached landing inherits the PR lock
  without its caller's heartbeat thread, so it starts its own (`pr_lock.Held.for_fork`).
- A landing on daniel-server that stops or stalls for three heartbeat intervals loses the
  turn, and its ssh session ends within the same time. Just before each merge, the holder
  reads whether that session has ended (`turn.SshLock.lost`). When it has, the holder gives
  the turn back and asks for it again instead of merging in a turn another landing may have
  taken. A batch member reads its holder's session, and a lost one ends the batch there.
- The landing reads its serial lock the same way just before the merge. When the session
  that held it has ended, the landing gives the lock up and polls again, so the merge rules
  take the lock again or wait for the serial landing that took it. Before each step past the
  merge, it takes a lost serial lock again while no other landing holds it. When another
  landing holds it by then, two serial landings run between merge and verdict at once. The
  landing's PR has merged, so it goes on to grade it, and its verdict carries a warning that
  names the overlap.
- The turn is not a safety gate. A landing that waits `merge_timeout` for it, or that cannot
  reach daniel-box, goes on without it, marks its draft ready and merges.
- The wait for the turn counts as waited. The merge wait gets one `merge_timeout` after it,
  and no branch update moves the end of the wait past twice `merge_timeout`. The pre-merge
  wait therefore stays inside the two merge budgets the `LAND_DEADLINE` sizing below counts.
- A merge made outside `land.sh`, or by a landing that went on without the turn, can move
  master under the holder. The holder then merges a tree no run tested, and master's run
  repeats every job, with the `pytest` legs running a selection (`docs/deploy/ci/ci-throughput.md`).

**A head whose only CI skipped as a draft is re-triggered once, then ends the wait if it skips again.** `ci.yml` runs
no job on a draft, so the push's run skips every job, the `prek` gate included, and `await_ci`
reads the head as pending. GitHub may start no run on a ready flip made seconds after the push.
PR #6069 was marked ready at 01:39:31 on 2026-10-24, its head's only run was created at
01:39:35 with every job skipped, and `land.sh` waited out its 1740s budget (#6077). No run was
cancelled, so `ci.yml`'s concurrency group did not cause it.

A head whose ready run was cancelled by a draft run created in the same second reads the same
way. On 2026-11-21, PR #9819's update and ready flip made two runs on one head. The draft run
cancelled the ready run through `ci.yml`'s concurrency group, and the ready run's `always()`
gate failed on the cancelled jobs. A cancelled run is no verdict, so `ci_stall.draft_skipped`
counts a gate that `ci_verdict.gates_failed_by_cancellation` names like a skipped one (#9822).
At least one gate must have skipped: a head whose runs were all cancelled is not a draft case.

- The merge wait prints the cause on the first poll that reads such a head.
- Once the head has stayed so for `stall.GRACE_S` (180s), the wait reads the PR's
  draft state. A PR still a draft keeps waiting, because marking it ready starts its run.
- A ready PR is converted to draft and back by the landing itself (`gh pr ready --undo <n>`,
  then `gh pr ready <n>`), once per head, and the grace starts again. The landing prints a
  line saying it did, and the toggled run's verdict then arrives inside the existing
  `merge_timeout` budget (#6546). A re-run of the skipped run would replay its draft event and
  skip again, which is why the landing toggles instead.
- The landing does not toggle while the head has a `ci.yml` run that can still give a
  verdict: one queued, in progress, or finished with a verdict. A run that finished `skipped`
  allows the toggle. A run that finished with no verdict, such as `cancelled`, allows it only
  beside a skipped run. A head with no skipped run is no draft case: a cancelled run there
  stops the toggle, and the landing takes no turn for it before it is green. The landing
  prints why it waits and restarts the grace.
  The ready run's `prek` gate gets its check run only once every job it needs has finished,
  so for those minutes `await_ci` reads only the draft run's skipped gate. A toggle then
  cancels the ready run: on PR 6443 it cancelled a run 32 seconds old, and on PR 6531 one 20
  minutes old (#6566). A failed read of the runs also stops the toggle.
- A second draft-skip on the same head after the toggle ends at `merge-timeout`, whose message
  says the toggle already ran. A toggle that fails also ends there, and names a PR left as a
  draft, because a draft PR never merges. The remedy is then a push, or the same two commands
  by hand.

**A head whose every check-run finished with no verdict has its newest cancelled run re-run
once.** GitHub never re-runs a cancelled run on its own, and such a head is no draft case, so
before this rule the landing held the turn without a log line until `merge_timeout` (#10291).
`await_ci` names the head with `ci_stall.NO_RUN_LEFT` once every check-run on it has completed
and the verdict still reads pending.

- The wait handles it like a draft-skipped head, with the same `stall.GRACE_S` grace and the
  same draft check. `scripts/deploy_tools/land_lib/stall.py:step` decides both.
- A ready PR's newest `ci.yml` run that finished with no verdict is re-run
  (`gh run rerun <id>`), once per head. Only the newest is re-run, because two re-runs in one
  concurrency group cancel each other.
- A `ci.yml` run that has not completed stops the re-run, because the re-run would cancel it.
  A failed read of the runs stops it too.
- A second no-run-left stall on the same head after the re-run ends at `merge-timeout`, and
  the message says the re-run already happened. That ending frees the landing turn.

`scripts/deploy_tools/tests/land_merge/test_land_stall_properties.py` holds the rule over
generated poll sequences. A ready head with nothing running never waits past the grace
without an action, a run is never started while another is in progress, and each head gets
at most one run of each kind.

**A check left pending under a completed workflow run ends the wait at `merge-timeout`.**
GitHub can leave a job `queued` with no runner after its workflow run reads `completed`. PR
#7975's required `pull + boot changed images` check did this on 2026-11-11. GitHub refused
every direct merge, and the landing waited about 75 minutes towards `merge-timeout` (#7996).

- `gh run rerun` refuses a completed run, and a `workflow_dispatch` run does not replace the
  PR's check. Only a new head commit gives the PR a fresh set of checks.
- Once the wait has sat on one head for `stuck_checks.AFTER_S` (600s), the merge wait reads
  that head's check runs and check suites on a poll where `await_ci` reads it green, and
  again every 600s after. A head that is not green is never read this way.
- A check still pending in a completed suite ends the wait at `merge-timeout`, exit 75. The
  message names the check and the remedy: push an empty commit to the PR branch, then re-run
  `land.sh`.
- A pending check in a suite still running is ordinary CI and keeps the wait. A failed read
  names nothing, so the wait goes on to its budget.

**Under `LAND_REQUIRE_AUTHOR=<login>` the arm refuses a PR by any other author.**
`renovate-agent-land@.service` sets it to `app/renovate`, so the unattended agent can only merge
Renovate's PRs (issue #2170). `--any-author` lifts it for a session that is allowed to merge the
PR; the unattended agent never passes it, because a `manual —` bump goes to a person through the
digest (issues #2746, #3420). An interactive shell leaves the
variable unset and never sees this.

**A lander unit can set a landing policy, which `--arm-merge` checks before any merge call.**
`land_lib/policy.py` owns the rules, and two settings switch them on.
`LAND_REQUIRE_BRANCH_PREFIX` requires a head branch in this repo, under the prefix, targeting
`master`. `LAND_APPROVAL_PATHS` names a file of path entries, and a PR changing a path under
one is refused, renamed files included. An entry holding `*` is a glob over the whole path, so
the T2 approval floor's `**/conftest.py` matches one at any depth. The same setting refuses a PR that changes a module the
landing process has imported. It also refuses a change that can run code on import with no import
line of its own: a non-empty `__init__.py`, an `__init__.py` leaving a directory that still holds
Python files, a symlink, an added `__main__.py`, a module beside a directory of the same name, and
a module at the top of one `sys.path` root that `land.py` inserts when it shadows a name in
another root.
Such code can enter `land.py`'s imports through a later approved PR whose diff never shows it.
`land_lib/policy.py:shape_hits` reads these from the file listing and from the tree at the pinned
head. `LAND_APPROVER` names a GitHub login whose latest
review, if it approves the head SHA, lifts that refusal. `LAND_REQUIRE_HEAD` names the head
SHA a caller's own checks read, and the landing refuses any other head. `LAND_REQUIRE_APPROVAL`
makes every landing need `LAND_APPROVER`'s approval of the head, whatever paths it changes.
The lander in `renovate-agent` sets both after its own floor check, which exempts routine changes and digest-only image
bumps that a path list would refuse. With any of these but `LAND_APPROVER` set, every merge path is pinned to the head SHA the checks read. A push after the checks fails
the landing, and a re-run checks the new head. `--verdict-file <path>` writes `PENDING`, then
the landing's result line and a `cause=` line, for a unit to hand on to the agent that started
it (`land_lib/outcome.py:VerdictFile`). A landing
that sets neither setting is unchanged, and `--any-author` lifts neither.
`homelab-claude-land@<n>.service` (the `claude-code` component's template, shipped in daniel-box's
host package) sets all four for the `claude` agent user's PRs, and a polkit rule lets that user
start it and do nothing else. That user's profile sets `LAND_HANDOFF_UNIT=homelab-claude-land`,
so its own `land.sh` starts the unit and reports the
unit's verdict line and exit code as its own (`land_lib/handoff.py`).

**The arm refuses a body whose closing keyword is not its own `Closes #N` line.** GitHub closes
an issue named after `close`/`fixes`/`resolved` however the sentence reads, so PR #2510's "Filed
and not fixed: #2509" closed the unfixed follow-up two seconds after the merge (issue #2513).
The refusal prints the offending line: `gh pr edit <n> --body-file` with the reference reworded
(`Filed for later: #N`), then re-run the same landing command. Expect to be rewording a
body another session wrote, since the fan-out agent opens the PR and a daniel-box session lands
it.

**The landing closes a closing reference GitHub left open.** PR #7295 merged with #7291 in
`closingIssuesReferences`, GitHub never closed #7291, and the backlog dispatched it twice more
(issue #7397). In step 1, `land_lib/closing_refs.py` reads each reference's state, waits 15
seconds for GitHub to catch up, and closes any issue still open. It leaves an issue reopened
after the merge and an issue in another repo open. A failed read or close keeps the verdict token
and the exit code, and its message and remedy end the `VERDICT:` line's detail. `cc-wait land`
prints that line, through a lander unit too. A PR merged without `land.sh` gets no such check.

**Open the PR with `--fill` and a body file — the same evasion, one command earlier.**
The worktree-containment check judges a command on its TEXT, so `gh pr create --title "…"` is
refused whenever the title carries `git`, `cd`, `worktree`, `write` or a construct the check
cannot parse — and a title here routinely names one, since it becomes the squash commit subject
and has to name the outcome. Rewording the title does not reliably help.

```
gh pr create --draft --fill --body-file <path>   # title from the commit, body from the file
```

`--draft` is the step D9 asks of a session: a draft's pushes start no job, and the landing
marks it ready or tests it in a batch, as the bullets on a draft say earlier in this
section. A PR that has to show a CI
result before anyone lands it is marked ready with `gh pr ready <n>`, which starts its run.

`--fill` takes the title from the commit subject, so the command line carries no title text to
judge, and `--body-file` carries no body text either. gh lets `--body-file` override the body
`--fill` would take from the commits. The file has to carry every `## ` heading of
`.github/pull_request_template.md`. The `block-footguns` hook denies a create or edit whose body
skips one, and a bare `--fill`, because rewriting the body after the PR opened was the
avoidable PR body rewrite in #3963. The class of false refusals narrowed after
Claude Code 2.1.257 (it fixed loops and heredocs that never touch git) and is not gone: a
`for … do gh issue comment …; done` was refused on its comment text on 2026-09-10 (issue #1431).
The rule generalises: keep the prose out of the command string and inside a file or a script.

## The merge wait

`--await-merge` polls the PR's state every 30s until it is merged and only then starts the
landing. While the landing holds the landing turn, it polls every 10s instead
(`docs/deploy/landing/landing-architecture.md`, *The holder polls every 10 s*). It reads the state, never the checks, so it is not hand-polling. Without it the session
has to notice the merge itself, which every landing on 2026-09-01 did with a hand-written
`until MERGED` loop. A PR still open after 92 minutes exits `LAND_GAVE_UP`: it is not being merged, and the
reason is on the PR. A landing that updates the branch waits 92 minutes more from the update,
because the updated head's CI runs the whole chain again.

**A conflicting PR ends the wait at once**, exit `LAND_FAILED` with `VERDICT: merge-conflict`, rather than
sitting out the wait. A PR that goes conflicting during the wait never merges, and
nothing on the PR says so — with several sessions landing at once, another merge moving master
under an open PR is the ordinary way it happens. Rebase onto master, push, and re-run the same
command. The wait tolerates a `mergeable` of `UNKNOWN` — GitHub computes the
field asynchronously — and bails only after two consecutive `CONFLICTING` polls, because the
base moving under a PR flips it for one poll.

**A PR whose own CI is red ends the wait too**, exit `LAND_FAILED` with `VERDICT: pr-ci-red`, quoting what
`await_ci.py` said. GitHub reports it only as `mergeStateStatus: BLOCKED`, the same word it
uses while the checks are still running. Ruleset 27167149's update restriction also holds
every PR into master at `BLOCKED` with every check green, so the word says nothing about the
checks. The wait never reads it: `await_ci.py` owns the verdict. The wait keeps going
while `await_ci.py` answers `pending`, which is what it answers until a required check
registers; that is the grace period, so no landing is cut short for polling before CI started.

**A merge GitHub refuses because a required check is failing ends the wait too**, with
`VERDICT: pr-ci-red` naming the check. `await_ci.py` reads `ci.yml`'s checks, and the ruleset
also requires checks from other workflows, such as `renovate config validator`. A refusal for a
check that is in progress or queued keeps the wait going. GitHub also refuses with one line that
names no check, `N of M required status checks are <state>.`. For that form the wait reads the
ruleset's required contexts and the head's latest check runs, and ends `pr-ci-red` when one of
them has failed (`land_lib/failing_checks.py:find`). A failing check turns green only on a
push or a re-run, so waiting held the landing turn for nothing: on 2026-11-27 the serial landing
of [#10458](https://github.com/DanielH2018/server/pull/10458) held the turn this way while
other landings waited.

**To read why a CI run went red, start with `ghread run failures`.** It takes a run ID, a SHA
or `--pr <n>`, and prints each failed job's test IDs, error lines and annotations. For one
master run it printed 1,117 bytes, where `ghread run logs --failed` printed 40 KB to 380 KB.
Read the full log only for a job whose failure the summary does not explain. To survey red
attempts across a date range, run `scripts/dev/ci_failures.py`. Its `N flaky` tally lists the
attempts that went red and then green on a re-run of the same commit. To survey one workflow,
pass `--workflow ci.yml`, which costs a fraction of the API calls of a survey over every
workflow.

**To grep a raw log for the errors that fired, match `##[error]`, not `::error`.** GitHub
writes an emitted `::error::` command into the log as a `##[error]` line. Each step's
`##[group]Run` header prints that step's script source, so a `::error` grep also returns the
guard lines of every step that ran, including the guards that passed. Most steps of
`promote.yml` carry such guards.

**A PR that bumps a forward-only pin merges only through the pin gate.** When the head moves
`k3s_longhorn_version` or `k3s_metallb_version`, `land_lib/pin_gate.py` runs before the direct
merge. It refuses while `DEPLOY_HOLD` reads anything
but `none`, and an empty or missing value refuses too. It also refuses while (`last-good`,
master tip] already changes the same pin. It then runs `runbook_gates.py longhorn-upgrade` or
`metallb-upgrade`, and a non-zero exit refuses. On a pass it posts the commit status
`homelab/upgrade-gates` on the head. `promote` requires that status, at most six hours old,
before it applies the bump, and holds without it (docs/deploy/flux-deploy-plane.md, *Forward-only
tags*). Every refusal ends the landing with `refused` and nothing merged. A merge made outside
`land.sh` bypasses the gate. For such a merge, `land.sh --regate <pr>` re-runs the gates for
the merged PR and re-posts the status without merging. It exits 0 when it posted and 1 when it
refused. The upgrade runbook's gate section, [docs/recovery/upgrades/longhorn-upgrade.md](../../recovery/upgrades/longhorn-upgrade.md),
has the operator-only fix-forward after a failed bump.

## The CI wait

**Do not hand-poll CI and do not hand-merge.** `await_ci.py` reads the same check-runs endpoint
through the same `hosts/lib/ci_verdict.py:ci_verdict` as `homelab-checkout-sync` and the
builder, so their verdicts agree by construction. Hand-polling cost 835
polls across 213 wait episodes before it existed.

An empty or incomplete check-run list is pending, never green. A bare
`gh run list --branch master --limit 1` is the wrong gate: GitHub creates the run for a freshly
pushed merge commit a moment after the push, so that query returns the *previous* master run,
green, and the wait returns at once having watched the wrong commit.

`cancelled`, `stale` and `skipped_by_concurrency` mean *no verdict for this SHA*, never *this
SHA is bad* — `_CI_NO_VERDICT_CONCLUSIONS` in `hosts/lib/ci_verdict.py` is the list, and a commit whose
merge was immediately followed by another reads `cancelled` permanently. The rule covers the
gate job too: ci.yml runs `prek` under `always()`, so a cancelled run still runs the gate, which
fails on its cancelled needs. `ci_verdict.ci_verdict` leaves that gate out unless a need in the
same run failed outright (#5931), and `homelab-checkout-sync` and the builder read it the same
way (#6007).
`await_ci.py` follows the tip in that case, but only once your commit is an ancestor of it. The log line is `<sha> has
no verdict (cancelled/stale) — following the tip <tip>`, and it is normal. It also fires when
the cancellation came before the `prek` job registered a check-run at all: the check-runs list
then never carries the required name, so `await_ci.py` reads the SHA's check-suites (a
`completed cancelled` suite with zero runs) to tell that from a fresh push. Before PR #775 that
case waited out the whole budget and exited 75.

GitHub sometimes drops a master push event, and then the commit never gets a CI run at all.
`await_ci.py` reads a SHA with no GitHub Actions check suite after `DROPPED_PUSH_GRACE_S` as
that case. It then takes the verdict of the nearest descendant on master whose CI has
finished, which is the rule `homelab-checkout-sync` and the builder already follow (#4621). The log line is
`<descendant>: CI green (GitHub never ran CI for <sha>; ...)`. A red nearest descendant ends
the wait red; a later green commit is not taken past it, since it may hold the fix your merge
commit lacks. The landing still deploys its own merge commit, whose tree no CI ran on by
itself; the `DECIDED:` marker on `descendant_verdict` records why that is accepted. When a
descendant's CI is still running, the wait exits 75 and says so, and a re-run converges once
that commit has a verdict. Past a red descendant, the wait skips a later commit that can never
get a verdict: one whose runs were all cancelled, or whose push GitHub dropped too. With
nothing left that can still settle, the wait ends red on its first poll after the grace period
rather than at its deadline (#4667).

**Three shapes end `ci-unproven` instead, because no re-run converges on them (#4641, #4649).**
`await_ci.py` exits `CI_UNPROVEN` and its line names the master tip and the way out:

`promote` refuses a commit without green CI (`.github/workflows/promote.yml`, *Refuse a dispatched
commit whose CI is not green*), so no route applies the tip without CI. A dispatched CI run starts
no promotion, because `promote` follows only a CI run from a push. The line therefore prints this
dispatch, with the tip's full SHA:

```bash
gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
```

- No commit from the merge commit to the tip has a CI run, which includes the merge commit
  being the tip. To run CI on the tip, run `gh workflow run ci.yml --ref master`. Once that run
  is green, run the `promote` dispatch, then re-run land.sh.
- The nearest descendant is red and a later one is green. While a later one's CI is still
  running, the wait keeps polling for it rather than ending red. Neither verdict changes, so a
  re-run of land.sh reads the same state. The tip contains your merge commit. To apply your
  change, run the `promote` dispatch, once the tip is green when the line says so.
- The nearest descendant is red, and GitHub never ran CI for the tip after it. The wait keeps
  polling until its deadline, since a freshly merged tip has no CI for its first seconds
  either. To give the tip a verdict, run `gh workflow run ci.yml --ref master`, then re-run
  land.sh. A green tip then ends the landing on the shape above.

**It waits on your merge commit rather than on the tip**, because `promote` publishes the
newest GREEN commit rather than only a green tip. A later merge whose CI is
still running no longer holds your PR. Waiting on the tip cost six landings in the 14 days to
2026-09-11 400-614s each, chasing a tip that moved again.

## The promotion wait

Every `containers_list` entry is in `k8s/services.yml`, so `promote`
and Flux apply every tag, and a change to a host's package waits for that host
(`scripts/deploy_tools/land_lib/host_wait.py:wait_for_hosts`). A `--tags` value that names no k8s
entry at the merge commit ends the landing `deploy-failed` with the cause `tag-miss`, because
nothing would apply it.

A landing waits on the promotion for a PR's k8s tags, on the host wait for a host package,
and on the health gate, and nothing else. H7.53 deleted its setup and Pi arms with the GitOps
deployer: **a PR that reaches only a setup role waits for master CI, then ends `nothing-to-deploy`**,
because nothing applies a setup role on its own.

**It scopes the derivation to the PR's own file list rather than a SHA range**, so another session's
merged work is not swept in. `gh` paginates that list at 100 files, so it falls back to
the diff from `--since` to the merge commit when the count disagrees — the only reason `--since`
exists. That range is wider than the PR, which is the safe direction, and the promotion's changed
set still names the k8s tags it gates. `--tags` overrides the scope entirely.

### Which landings wait on promotion

**Every derived tag is a k8s tag.** Step 4 reads the k8s entries at the merge commit
(`land_lib/promotion.py:split_k8s`) and takes every such tag out of the list.

**The changed set names the k8s tags, not the PR's paths.** `split_k8s` drops a path-derived
k8s tag and keeps one `--tags` named. Land-wait's changed set, joined with any `--tags`, names
the k8s tags the gate grades and the annotation names. A
shared template, an inventory edit or a `manifests` change therefore gates exactly the tags whose
render moved. The
gate renders the merge commit from a snapshot, because the primary checkout may not hold it yet.
A `cluster-vars` change moves the footprint of every substituting tag, so
D3.4's interim `--also cluster-vars` went in the same PR.

**A PR that leaves the bundle as it was does not wait.** After master CI is green, the landing
renders the bundle at the merge commit and at its first parent and compares every byte
(`land_lib/bundle_moved.py:bundle_moved`). When they are equal, Flux has nothing of the PR's to
apply, so the landing goes to the host wait, or ends `nothing-to-deploy`. The two renders take
about 20 seconds. In a replay of 96 landings from the week to 2026-12-24, 47 had an unchanged
bundle, and each had waited 463 s on average for a promotion that applied none of its changes.
Four cases wait without a comparison, or whatever it says:

- `--tags` named a k8s tag.
- GitHub truncated the PR's file list.
- The PR changes code, a pin or a dependency that `promote.yml` runs with
  (`land_lib/bundle_moved.py:PROMOTION_CODE`). PR CI cannot run that workflow, so the promotion
  is the first run of the change. A wait whose changed set names no tag waits on `homelab` alone
  and gates nothing.
- A snapshot or a render failed.

A PR of documents and tests alone needs no render
(`lib/path_kinds.py:moves_the_bundle`).

`land.sh` runs `promote.py land-wait <merge commit>`. The wait never follows one
`promote` run, because GitHub may evict a queued run and a later run may promote a newer commit.
Instead it reads the cluster every 30 seconds:

- **The changed set.** It waits on `homelab` and every Kustomization whose `footprint` differs
  between the merge commit's `digests.json` and the one on the newest published ancestor of its
  first parent (`scripts/deploy_tools/changed_set.py`). A file that is missing or unreadable
  widens the wait to every Kustomization, and the progress line says so. `sha-<merge commit>`
  is usually not published when the wait starts, so the wait widens until it is.
- **`settled`.** Every expected Kustomization is Ready, and its
  `status.lastAppliedOriginRevision` names the merge commit or a commit R that descends from
  it. When the changed set holds `soak`, as it does whenever it holds a tag, R must also carry
  a `flux/soak` `success`. The tags read Ready before the soak Job reaches a verdict, so
  `land-wait` reads R's combined status with `gh` on each poll until the soak has one. No
  status, or a `pending` one, keeps the wait going. `land-wait` then writes one
  `deploy-annotation` line with `source=promote`, and the landing goes on to the health gate
  for each k8s tag.
- **`deploy-failed`, cause `soak-failed`.** R carries a `flux/soak` `failure` or `error`.
  The wait ends at once rather than waiting for `verify` to write `DEPLOY_HOLD`. The line
  prints the read-only command that names the services the soak failed:
  `kubectl -n flux-system get pods -l app=soak -o jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'`.
  `verify` holds the same revision, and for a revision with no snapshot role resets `prod`
  (`docs/recovery/drills/volume-snapshot-drills.md`, *Choosing the branch*). A failure read once `homelab`
  has moved to a descendant of R does not end the wait: a later revision superseded R's
  soak, which exits once `homelab` leaves R (#5704), and the wait reads that revision's soak
  instead (D7.2).

  The wait also goes on after a failure that the `soak` Kustomization does not confirm. A PR
  that changes `kustomize-controller`'s flags or resources replaces the pod that is waiting on
  the soak Job. The old pod posts `failure` as it stops, with the message `context canceled`,
  and the new pod waits on the same Job. GitHub's status does not carry that message, so the
  wait reads the Kustomization's `Ready` condition. Only `False` with reason
  `HealthCheckFailed` and any other message is a failed soak
  (`scripts/deploy_tools/kustomizations.py:health_check_failed`). A failure that no health
  check produced, such as a manifest that does not apply, ends the wait through `verify`'s
  hold.
- **`deploy-failed`, cause `promote-held`.** `DEPLOY_HOLD` holds a value other than `none`. The
  line names the held SHA and, for a `failed=` hold, the failed names, and says whether any
  of them is one of this PR's services. The held SHA is the newest commit the promotion
  carried, which may be another PR's, so a hold naming none of this PR's services was most
  likely caused by another merge in it, or by a run it superseded (#6199). The
  `LAND-RESULT:` line carries the same answer for a program as `hold_owner` (*The
  `LAND-RESULT:` line*). Clearing the hold is
  the operator's decision, approved through the permission prompt the agent's clear raises. `promote`'s `settle` job writes a `failed=` hold when a promotion fails
  its verification (`docs/deploy/flux-deploy-plane.md`, *Verification*).
- **`nothing-to-deploy`, from land-wait's `suspended`, exit 0.** Every tag Flux applies for
  the PR is `suspended` in the merge commit's `digests.json`, so Flux applies nothing for
  them until a PR removes their `flux_suspend`. The wait ends at the first poll that reads
  that file and a `none` `DEPLOY_HOLD`, rather than polling to `gave-up`. A hold still ends
  it `deploy-failed`. When only some of the PR's Flux tags are suspended, the wait leaves
  the suspended ones out and settles on the rest, and the gate leaves them out too. The
  suspend PR itself ends this way, before any promotion applies it: the suspend takes hold only once `last-good`
  carries it, so check that `probe.py landing` shows `last-good` at or past the merge commit.
  A change to a suspended tag cannot reach master through CI, because `render_diff_gates.py`
  refuses it. One that races past the gate does not end here: `promote.py decide` holds it
  as `suspended-changed`, and the wait ends `deploy-failed`, cause `promote-held`
  (`docs/deploy/flux-deploy-plane.md`, *Stopping one service: `flux_suspend`*).
- **`needs-manual-apply`, from land-wait's `suspended`, exit 1.** The same wait, on a PR that
  also owes a plane a hand applies or a setup role's other hosts. The output names what is
  owed and each host package the landing did not wait on, and the gate does not run. The
  suspend PR itself owes neither, so it keeps `nothing-to-deploy`. A PR that changes a host
  package and owes neither goes on to the host wait, and its verdict comes from that wait.
- **`deferred`, cause `promote-timeout`, exit 75.** No promotion covered the merge commit
  within twice the promote timeout (83 minutes,
  `scripts/deploy_tools/promote_lib/wait.py:LAND_WAIT_TIMEOUT_S`), or within twice
  `verify`'s wait on the listed `soak` Kustomization's `timeout`, whichever is later. The
  soak's `timeout` grows with every flux-owned Kustomization. Look first at the
  `promote` workflow's failed `publish` jobs: a publish refusal leaves no `sha-<commit>` tag
  to promote. The next promotion may still cover the merge commit.
  The 83 minutes count again from each poll that reads a verification of an earlier commit
  in flight, for up to `wait.py:IN_FLIGHT_WAIT_S`. M's `decide` waits on that verification
  before it promotes M, so two merges minutes apart would otherwise give up on a promotion
  that passes later (#5164).
  A lander that is killed at a fixed time sets `LAND_DEADLINE`, the seconds after `land.sh`
  starts by which the landing must print its verdict. The wait then gives up 10 minutes
  before that deadline, whatever is in flight, and the landing still ends `deferred` with a
  ledger line (#5199). So on a lander unit the wait can give up before twice `verify`'s wait.
  `homelab-claude-land@.service` and `renovate-agent-land@.service` each set 41460. After the merge
  and master CI budgets, that leaves the wait room for `verify`'s wait on the rendered soak,
  once, and the `promote` workflow's `contexts`, `images`, `render` and `publish` jobs at their
  timeouts. It also covers one measured rebuild of every built image by a commit queued ahead
  (#5431). `images` counts at its 20 minutes because published tags build images since D5.14
  handed ical-proxy and homelab-mcp to Flux (#5466). D5.16 raised the deadline from 18000,
  because code-server's `code-server-prepull` Kustomization, which covers its image's slow
  pull from GHCR at a 4500s `timeout`, put the soak's `timeout` at 14070s and left the wait
  3544 seconds short. D5.20 then published sonarr, radarr and mosquitto with two verify
  Kustomizations, which put the soak's `timeout` at 14934s, so D5.16 raised the deadline
  again, to 25200. n8n's flip added `n8n-prepull` at a 3600s `timeout` and put the soak's
  `timeout` at 15894s, and later flips took it to 17130s. The flip that handed karakeep,
  pi-peer-backup and media-volume to Flux added karakeep's 1200s budget, its snapshot and
  three verify Kustomizations. That put the soak's `timeout` at 18114s and left the wait 388
  seconds short, so the flip raised the deadline to 28800, which leaves 3212 seconds of
  headroom (#5512, #5566, #5546, #5652). The master CI budget then rose from 1200s to
  4620s, which is `ci.yml`'s longest `timeout-minutes` chain into the `prek` gate plus 10
  minutes of queueing (`land_lib/options.py:CI_TIMEOUT_S`). Every host-package landing had
  ended on `ci-timeout`, because the `host_packages` jobs alone run about 20 minutes. The
  deadline and every bound above it rose by the same 3420s, to 32220 (#6857). The
  `host_packages` timeout then rose from 45 to 60 minutes, because a slow Ubuntu snapshot
  mirror took a leg to about 56 minutes. That moved the master CI budget from 4620s to
  5520s, and the deadline and the Renovate bounds above it by the same 900s, to 33120
  (#7128). The merge budget then rose from 2700s to the same 5520s, because a PR's own CI
  runs that chain and a landing ended `merge-timeout` while its CI could still go green.
  A branch update starts that chain again and gives the wait one more budget, so the
  deadline counts two merge budgets. It and every bound above it rose by 8340s, to 41460
  (#7129).
  `hosts/tests/repo_crons/test_lander_deadlines_cover_the_soak.py` renders the published bundle
  and fails once a newly published tag outgrows that headroom (#5427).
  Inside the no-promotion window around the weekly reboot, `decide` defers every promotion (D5.2b2),
  so a landing that merges as the window opens waits up to 22200 seconds before any
  promotion starts. The first poll inside the window moves the cap by the window's remaining
  length, up to the unit's `LAND_WINDOW_GRACE`. Both lander units set the window's full
  length, and every bound above `LAND_DEADLINE` covers it: homelab-claude-land's `TimeoutStartSec` of
  19h, and the 1071min the Renovate lander unit sets, with `land_renovate_pr.py`'s `LAND_TIMEOUT_S`. The
  Renovate lander needs it too: its unit runs on after the session ends, so a landing started
  late on a Saturday can still be waiting on Sunday's window (#5457).

`DEPLOY_HOLD` is the one hold. It stops every promotion, so it ends `land-wait` for a
flux-owned tag.

`land-wait` reads the Kustomizations with the read-only `kubectl`, ancestry with
`git merge-base --is-ancestor` in the primary checkout, `DEPLOY_HOLD` with
`gh variable get`, and, once the tags have settled, R's `flux/soak` status. Each of the last
two is one authenticated GitHub call per poll, at most 240 an hour. A read that fails keeps
the wait going, and an unreadable Kustomization list never reads as `settled`.

`land.sh` runs from the primary checkout wherever you invoke it. One read asks about the primary:
the diff-derived tag list a truncated file list falls back to.

### A PR that adds an edge beside a change is refused before it merges

CI's **Render-diff gates** step, in the `pr_gates` job on pull requests only, runs
`scripts/validate/render_diff_gates.py --base HEAD^1`. It renders the cluster at the base and
at the merge commit with `homelab-render cluster`, each side with its own tree's renderer. A
tag counts as changed when its `cluster/<tag>/` output moved. The gate refuses five shapes,
and keeps the arm numbers its history gave them:

- **Arm 2, edge first.** A tag that is flux-owned at the base and at the head gains a
  `dependsOn` edge, and its own render moves in the same PR. A tag that becomes flux-owned in
  the PR is not judged, because its Kustomization is born with its edges. **To split an arm-2
  refusal, land the edge alone first**, then the change.
- **Arm 3, removals.** A flux-owned object dropped without a `Removes-Object:` trailer, a whole
  tag's objects included (`docs/deploy/flux-deploy-plane.md`, *Retiring a flux-owned service*).
- **Arm 5, suspended tags.** A change to the render of a tag `flux_suspend` holds.
- **Arm 6, the tag rule.** A tag leaves the render while its role directory stays, `flux` is
  missing, or a tag whose base render holds a PersistentVolume leaves at all. The publish job
  runs the same rule against `prod`, so a PR whose checks ran on an old base still fails there
  (`docs/deploy/flux-deploy-plane.md`, *The tag rule*).

The gate has no bypass, because a bypass would become the default route. A render that fails at
either end exits 2, and the step fails without a verdict.

**HISTORY — arm 1, plane order, went in D6.12.** Until every k8s role was flux-owned, arm 1
refused a PR that changed two roles on different planes along one dependency edge, because
`land.sh` applied the Ansible half and `promote` the Flux half in whichever order they
finished. The module was `cross_plane_order.py`. D5 left no Ansible-owned k8s role, so the arm
had no subject, and D6.12 deleted it with the replay script that measured its cost.

### A cluster pin moves forward, one step, alone in its PR

Merging `k3s_longhorn_version` or `k3s_metallb_version` is the upgrade, and neither upgrade
runs backwards. CI's **Cluster pin checks** step, in the `pr_gates` job on pull requests only,
runs `scripts/validate/cluster_pins.py --base HEAD^1`. It reads each pin from whichever role
YAML file holds the key at the base and at the merge commit, and refuses five shapes:

- **A decrease.** A revert PR of a bump fails here. To undo a bump, fix forward in a PR that
  keeps the version.
- **A skipped Longhorn minor.** `v1.12.1` to `v1.14.0` is refused, and so is a major bump.
  Bump one minor release per PR.
- **A bump that shares its PR.** A PR that bumps a pin may change only the role directory
  that holds the pin, which carries its vendored file, and docs. A test, `renovate.json` or
  another role goes in a PR of its own. `land.sh`'s land gate relies on this refusal.
- **Two pins bumped together.** Bump each pin in its own PR.
- **A pin set outside the role file that holds it.** Inventory, play vars, `include_role`
  vars and `set_fact` override a role default, so a pin there would move the deployed version
  while the role file stays put. The check matches the key at any indent, as YAML `key:` or
  flow `{key: v}`, in every YAML file under `k8s/` and `estate/`, in `hosts/vars.yml` and in
  each `hosts/<host>/vars.yml`. It skips a comment, which starts at a `#` that opens the line
  or follows whitespace outside a quoted value. A quoted `#`, as in `{note: "a #b"}`, is part
  of the value. A `-e` passed at run time is outside its reach.

A PR that moves a key into another role at the same version is no bump, so none of the first
four applies to it. A key set in two role files at one commit, or a value that is not `vX.Y.Z`,
exits 2: the check cannot judge it. There is no bypass.

## The `LAND-RESULT:` line

`land.sh` prints one machine line just above its `VERDICT:` line
(`land_lib/ledger.py:result_line`). A program reads this line and never the sentence beside
it. `land_lib/detach.py:result_in` returns its fields by name, so a field added at the end
breaks no reader.

```text
LAND-RESULT: verdict=<v> cause=<c> exit=<rc> pr=<n> sha=<8 hex> tags=<count> hold_sha=<sha> hold_owner=<owner> merge=<40 hex> next=<action> needs=<40 hex>
```

A field the landing never reached reads `-`.

- `verdict`, `cause` and `exit` are the landing's verdict, its cause and its exit code.
  Cause `landing-live` beside `refused` and exit 75 means no landing started, because
  another landing of the PR is live (*One landing of a PR at a time*). Cause `pr-closed`
  beside `refused` means the PR was closed without merging; it keeps `refused`'s
  `next=fix-and-rerun`, and backprop's landing signal does not count it. Cause `head-stale`
  beside `refused` means master changed a path the PR changes since the run that tested the
  head `LAND_REQUIRE_HEAD` names. It keeps `next=fix-and-rerun`, because only a new head
  lands, and the unattended Renovate agent retries on it
  (`docs/repo/renovate/renovate-agent-bounds-and-digest.md`). Seven more causes
  exist only to change `next`:
    - `outside-diff` beside `unhealthy`: the PR's diff reached none of the unhealthy tags
      (*An unhealthy tag the PR's diff did not reach*).
    - `updater-not-due` beside `deferred`: a host's updater timer is not armed, or its next
      fire is more than 45 minutes away, so the detail names the updater's start command.
    - `own-red` beside `ci-red`: master CI is red on the merge commit itself and green on
      its first parent, so this PR's change turned master red.
    - `master-moved` beside `refused` and exit 1: master moved past something the landing
      needs, and a re-run catches up, so `next=rerun`. Either the landing already re-ran from
      a fresh checkout and master moved past its landing code again before the merge, or
      master changed a path the PR changes since the run that tested its green head. A head
      that needs replacing does not carry it: an approved one carries no cause, and one
      `LAND_REQUIRE_HEAD` names carries `head-stale`.
    - `checkout-behind` beside `refused` and exit 1: a lander unit's checkout holds older
      landing code than master, and nothing merged. The same command lands once
      `homelab-checkout-sync` has brought the checkout to the commit `needs` names, so
      `next=rerun`. The unattended Renovate agent waits for that and retries.
    - `read-failed` beside `refused` and exit 1: a GitHub read or a git fetch still failed
      after its retries, before anything merged. GitHub never answered or refused the
      caller's rate, so the PR needs no fix and `next=rerun`. A 4xx answer carries no cause,
      and neither does a read that fails once the PR has merged.
    - `needs-approval` beside `refused`: the landing policy needs the operator's approval,
      and the operator's latest review does not approve the head, so `next=operator`.
- `sha` is the merge commit's first 8 characters, and `merge` is the whole commit. A landing
  that merged nothing prints `-` for both.
- `tags` counts the tags the landing waited on. After the promotion wait that is every tag
  the promotion carried, other PRs' included.
- `hold_sha` and `hold_owner` are set beside cause `promote-held` only. `hold_sha` is the SHA
  `DEPLOY_HOLD` held. `hold_owner` says whose failure the hold records
  (`promote_lib/wait.py:hold_owner`):
    - `own`: a `failed=` name is one of this PR's own services.
    - `other`: the hold names failures, and none is one of this PR's services.
    - `unattributed`: the hold names no failure, or this PR has no service. Nothing ties
      the hold to this PR, and nothing clears the PR of it.
- `next` is what the session that ran the landing does next. `land_lib/outcome.py:NEXT`
  maps each verdict to one action, and a cause or an exit code overrides the verdict's row
  where it decides. `cc-wait land` ends its detail with `; next=<action>`.
    - `done`: nothing is left for the landing. Still exercise the change itself.
    - `rerun`: re-run the same `land.sh` command.
    - `wait:landing-clear`: wait with `cc-wait landing-clear`, then re-run it.
    - `follow:land`: another landing of the PR is live. Wait on it with the `cc-wait land`
      command its verdict prints, and do not re-run `land.sh`.
    - `fix-and-rerun`: change what the detail names, then re-run.
    - `dispatch-and-rerun`: dispatch the workflow runs the `ci-unproven` detail names, then
      re-run. The PR needs no change.
    - `fix-builder-and-rerun`: repair the host package builder the `unbuilt` detail names
      (`probe.py builder`), then re-run. The PR needs no change.
    - `apply-by-hand`: apply what the remediation lines name. A re-run ends the same way.
    - `operator`: the next step needs the operator, such as a `sudo` command or a soak
      failure to triage. Report it and stop. A verdict with no `NEXT` row reads `operator`
      too, rather than ending the landing in a traceback with no `VERDICT:` line.
- `needs` is set beside cause `checkout-behind` only. It is the newest master commit that
  changed landing code, so a checkout at or past it holds all of master's landing code, even
  when newer commits sit on top.

Only `land-wait` can compute `hold_owner`. It holds the raw hold value and the PR's own
services together. The ledger's tags are widened with every tag the promotion carried before
the line is written, so an owner worked out from them would blame this PR for another PR's
failure, which is the wrong blame #6199 fixed in the prose.

### A PR that merged behind a hold

Clearing `DEPLOY_HOLD` starts no promotion. `promote.yml` runs after a green CI run on
master, on the Sunday schedule, and on a dispatch, and a variable write is none of those.
The next promotion covers the merge whichever commit starts it: `promote.py decide` ignores
its trigger and walks master from its tip back to `prod`, so it promotes the newest eligible
commit, and that commit descends from the merges the hold stopped.

A re-run of `land.sh` on the merged PR starts no promotion either. `--arm-merge` is a no-op
on a merged PR, and the landing goes straight to the promotion wait and then the health
gate. So the re-run is what verifies the merge, and it needs a promotion to wait on:

- When master has taken a later merge since the hold, the CI run of that merge starts the
  promotion and the re-run settles on it.
- When nothing has merged since, the re-run waits `LAND_WAIT_TIMEOUT_S` and ends `deferred`,
  cause `promote-timeout`. The operator who clears the hold also dispatches `promote` for the
  tip, as *Clearing a hold* in `docs/deploy/flux-deploy-plane.md` says:
  `gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>`.

The command to re-run is the one the landing started with, after `cc-wait landing-clear`
ends 0.

## Reading a `deploy-failed`

**`deploy-failed` does not say what went live.** `land.sh` runs no deploy itself, and `promote`
and Flux apply master whatever a landing's verdict was. The cause beside it says which stop this
was, and each one leaves a different state:

- `tag-miss`: no k8s entry declares a tag named on `--tags` at the merge commit, so nothing applies
  that tag. `promote` and Flux still apply the rest of the merge, so a tag named beside it can be
  live. To gate the rest, re-run with the tag corrected.
- `promote-held`: `DEPLOY_HOLD` stops every promotion, and the hold does not say whether this merge
  went live. `decide` writes a forward-only or `suspended-changed` hold before `prod` moves, and
  a hold set by hand moves nothing. A failed verification's hold follows a move of `prod`, so
  Flux may have applied this merge already. `settle` then resets `prod` to `last-good`, unless the
  held commit changes a forward-only tag or a snapshot role. An earlier promotion can also have
  carried this merge before the hold. To see where it stands, compare the merge commit with the
  `prod` and `last-good` commits `probe.py landing` prints.
- `soak-failed`: Flux applied revision R and R's soak then failed, so the change is
  live and `promote`'s verify holds it.
- `reconcile-held`: a host the landing waited on reads `homelab_host_reconcile_ok` 0. Its failed
  reconcile holds every update, the package of this merge included, until the operator fixes the
  cause and runs the `homelab-updater --clear-hold` command the detail names (*Waiting for a
  host to apply its package*).

## The health gate

The health gate renders from a detached worktree of the same commit. `probe.py health <tag>`
enumerates the workloads to check by rendering the role's manifests from the checkout it runs
in, so gating a brand-new role from a primary that has not pulled it yet enumerates nothing and
reads `skipped` — green, on the landing that most needs a gate. That worktree takes no lock. If
it cannot be made at all, the landing reports `unhealthy` rather than gating the primary — the
one exception being a primary that already contains the commit.

A gate run by hand has the same exposure. An orchestrator worktree locked hours behind master
holds old role templates, owners and alert tables, and a `probe.py health` run from it grades
the live workload against them (#5912). The `block-footguns` hook denies `probe.py health` from
a linked worktree that holds an older copy of a `k8s/`, `estate/` or `scripts/` file
`origin/master` has changed. The denial names the same command run from the
primary checkout. Rebasing the worktree onto `origin/master` also clears it. `land.sh` runs the probe as a subprocess, so the
hook never sees the gate above.

A gate that could not read is not a failed gate. `probe.py health` exits 75
(`PROBE_UNREADABLE`) when it cannot reach the store it reads, such as Traefik answering `no
available server` while Prometheus rolls. The workload was not graded, healthy or not. When no
other tag reads unhealthy, or only on inputs the PR declared (*A PR that stops a workload on
purpose*), `land.sh` asks the gate again every 30 seconds for up to 5
minutes (`health_verdict.UNREADABLE_RETRY_S`). The PRs that hit this roll the store
themselves, and the store's roll takes about 30s. Only a store still unreadable after that
ends the landing `deferred`, exit 75, cause `gate-unreadable`, with
`outcome.UNREADABLE_GATE_NOTE`. No tick gates
health, so `cc-wait land` reports this deferral as `gave-up`: re-run `land.sh` to grade the
deploy. PR #5533's landing read `unhealthy` this way on 2026-10-18 while its pod was `1/1
Running` (#5543). Before the retry, 29 landings in the 14 days to 2026-11-09 deferred on an
unreadable store, and 22 of them were never re-run.

The gate's worktree sits at `origin/master` whenever that contains the deployed commit, not at
the merge commit. `probe.py health` refuses a role whose files `origin/master` changed after
its tree's HEAD, so a gate pinned to the merge commit deferred on every re-run once a later
commit touched a landed role (#7816). The tip can carry a role change `promote` has not applied
yet. The gate then grades the live workload against that newer definition, which the probe
would otherwise refuse to grade at all. When master moves while the gate runs, the probe still
refuses, and the landing ends `deferred`, cause `gate-stale`, with `outcome.STALE_GATE_NOTE`
rather than the store wording. `cc-wait land` reports that deferral as `gave-up` too: re-run `land.sh`.

### An unhealthy tag the PR's diff did not reach

The gate covers every tag of the changed set, which holds more than the tags the PR changed.
A tag that depends on a changed one joins it, so a PR to traefik's role gates every routed
service. The verdict stays `unhealthy` for a fault on such a tag, because a PR that breaks a
dependency breaks its dependents. The `VERDICT:` line then names the tags the diff did not
reach (`land_lib/health_verdict.py:health`).

- **The digests decide what the diff reached.** `WaitResult.moved` holds the tags whose own
  render moved, and the tags the PR's paths name join them. Every other gated tag came in as a
  dependent. When the older `digests.json` belongs to an earlier ancestor than the first
  parent, a tag another merge moved counts as reached too.
- **Cause `outside-diff`, `next=rerun`**, when every unhealthy tag is outside the diff and no
  tag went ungraded. Find out what broke the tag, then re-run once it is healthy. One
  unhealthy tag the diff did reach keeps the plain verdict and `next=fix-and-rerun`.
- **A widened changed set never sets the cause.** It gates every tag because no digests could
  be compared, so the PR's paths are the only evidence. The line says which unhealthy tags no
  path of the PR names, and the log says why the set widened.

### A PR that stops a workload on purpose

A drill, or a migration that holds a service at 0 replicas, fails the health gate by design. The
PR declares it with one line per failing input, in the message of any of its commits. Push the
line before the first `land.sh` of the PR, because a later one does not count:

```text
Intended-Outage: <tag> <input>
```

- `<tag>` is the deploy tag the gate reads as failing.
- `<input>` is an alert's name, such as `PVCFull`, or the `instance` of a probe that
  reads 0, such as `http://airflow-scheduler.homelab.svc.cluster.local:8974/health`. A failing
  `probe.py health <tag>` prints each name on its `PROBE-FAILING:` line
  (`scripts/lib/failing_inputs.py`).
- The gate fails on a critical alert, a `verify="true"` alert, and a probe. Any other warning
  alert never fails it and needs no line. `AirflowSchedulerDown` is one: the drill that fires it
  declares the probe.

When the declared inputs are the only ones failing, the landing ends `intended-outage`, exit 0,
and the line names each input it saw. It ends `settled` when nothing failed. It stays
`unhealthy` when any other input fails, on that tag or another
(`scripts/deploy_tools/tests/land_deploy/test_land_gate_grade_properties.py::test_a_landing_is_green_only_when_every_failing_input_is_declared`).

- **Some failures cannot be declared.** A rollout that did not finish, a probe that stopped
  reporting and a container on the Pi print no `PROBE-FAILING:` line.
- **A line added after the PR's first landing attempt never counts.** The `VERDICT:` line names
  each one it ignored
  (`scripts/deploy_tools/tests/land_deploy/test_land_gate_grade.py::test_a_line_added_after_an_unhealthy_landing_is_refused_by_name`).
  Any landing is an attempt, one that ended before the merge included. A line the first attempt
  held still counts after a rebase.
- **A commit status records each attempt.** Before any other step, a landing posts
  `homelab/landing-attempt/<pr>` on the PR's head (`land_lib/first_attempt.py`). GitHub stamps
  the time, and its API cannot edit or delete a status, so the PR's author can add a later record
  but cannot move the first. A landing that cannot post it ends `refused`.
- **The gate reads the first record only when it needs one.** That is when a tag failed and the
  PR's commits carry a line. It looks on every head GitHub's activity log lists for the branch,
  so a force-push hides none. When the commits or the record cannot be read, no line counts, and
  the `VERDICT:` line says why.
- **The declaration does not reach the soak.** A declared alert that is critical or
  `verify="true"` can still fail `flux/soak`, which ends the landing `deploy-failed` before the
  gate runs.
- **`intended-outage` is not `settled`.** A later landing that ends with it does not clear an
  earlier `unhealthy` landing of the same tags on the deploy UI (`outcome.REGRADED_BY`).

### What the gate catches that promote's verdict and the soak do not

The gate stays a separate step after `promote.py land-wait`, because it reads three things the
soak never reads. Its probe half requires a fresh `probe_success` of 1 for each ingress route,
and the soak sees only a home-critical route's probe, once `IngressProbeFailedCritical` fires.
A warning-tier route's `IngressProbeFailed` is a warning, which the soak ignores. The gate's
`--docker` path grades the Pi's Compose services, which Flux does not deploy. The gate also
reads a CronJob's last run. The soak reads pod restarts, and critical or `verify="true"` alerts,
in the services R changed (`scripts/renderer/job_files/flux_soak.py:judge_alerts`).

A measurement over 2026-11-21 to 2026-12-21 decided it (#12775). The source is the `landing`
annotations both k3s hosts write to Loki, which cover both hosts for the whole window. Each
host's `landing-verdicts.jsonl` covers less: daniel-box from 2026-12-04, daniel-server to
2026-12-18. The per-tag lines of each `unhealthy` came from the transcripts of the sessions that
ran those landings.

- **The gate read `unhealthy` after `land-wait` settled 6 times**, all on daniel-box.
  - 1 was a defect the PR introduced. #10249's vaultwarden allowlist answered the ingress
    prober 403, and #10271 fixed it. `homelab/promote-verdict` and `flux/soak` both read
    `success` on that revision. Vaultwarden's route is warning-tier, so the soak never read its
    probe.
  - 2 were real faults on a tag the PR did not change: wg-easy on an overloaded Pi (#10201),
    and Longhorn's `PVCFull` on slskd's claim (#10793).
  - 1 was a CronJob run that passed on its next run: configarr's health check (#10215).
  - 2 were the PR's own intended effect: a drill that stopped Airflow's scheduler (#11125), and a
    restore that held it at 0 replicas (#12728).
- **`land-wait` and promote's verdict disagreed on the same revision once.** The `verify` job
  of `promote` failed #12723's k3s upgrade while k3s restarted under it. The operator cleared the hold and
  re-ran the soak, and `land-wait` settled on that revision. Its `homelab/promote-verdict` status
  stays `failure`. Every other revision whose verify failed ended its first landing `deploy-failed`.
  Two re-runs (#12666, #11339) settled on a later promotion that superseded the failed one; the
  revision is inferred from promote's run times.
- **No landing deferred on either later check alone.** No landing ended `promote-timeout`,
  `gate-unreadable` or `gate-stale`. All 4 deferrals in the window came from the host wait.

**Verify the change, not just the workload.** The `VERDICT:` line gates the rollout and the 180s
restart window. It cannot see whether *your change* took effect: an Authelia 302 fires in the
middleware before the backend is reached, and 19 dead Grafana panels sat behind a 1/1 pod.

## `deferred`, `needs-manual-apply`, and what a hand still has to run

`deferred` (`LAND_GAVE_UP`, exit 75) means the landing gave up waiting and a re-run of
`land.sh` completes it: no promotion covered the merge commit in time (cause `promote-timeout`),
a host's package is not yet applied, or the health gate could not read its store (cause
`gate-unreadable`) or found its tree older than `origin/master` (cause `gate-stale`; see *The
health gate*). A host deferral whose updater timer is not armed, or not due inside the wait,
carries cause `updater-not-due`. `cc-wait land` ends the wait as `gave-up`, exit 3, for each
of those four causes, read from the `LAND-RESULT:` line rather than the note beside it. It ends
the wait as `deferred`, exit 4, for any other.

**Read every remediation line, not the first one.** One PR can reach two of these at once, for
example a rotated secret and a host package, and the verdict then prints one line per half.

`nothing-to-deploy` also covers a PR that reaches only a setup role: nothing applies it on its
own (*The promotion wait*).

One thing sits in the position of needing a hand:

- **A rotated secret** has no path to match: a secret's value lives in no role's template, so
  `secrets/secrets.yml` derives zero tags however many roles consume it. The landing compares
  each key's ciphertext across the PR's own range, without decrypting, and names each changed
  key it leaves stale (`stale_copies.unapplied_keys`). It reads every copy and every reader
  at the merge commit, so a reader that another PR merged first counts. A k8s reader's copy
  is fresh when `cluster-vars.source` records the key's new ciphertext. A host's copy is
  fresh when the PR changed that key in `secrets/hosts/<host>.sops.yaml` and the merge
  commit still holds the PR's copy. Another PR's sync changes the ciphertext too, but it can
  carry the old value. A key with its own file under `secrets/values/` has no copy to go
  stale, and the landing does not read its move there as a rotation. A key with a copy in
  `stale_copies.OUTSIDE_THE_TREE`, such as Bazarr's API keys, is always named, and so is a
  key no file reads. A rotation that refreshed every copy ends `settled`. Without a readable range the
  landing names no key and ends `needs-manual-apply`. Run
  `uv run python scripts/secrets_mgmt/secret_rotation.py consumers <secret>` for who holds a
  stale copy and the repair command per plane.

## Waiting for a host to apply its package

A PR that changes a path under a member of `HOST_INPUTS` (`hosts/`, the inventory, the
renderer and the other members `renderer_lib/host_inputs.py` lists) is a host candidate. Resolve
sets the flag from the file list and renders nothing, because it reads the merge commit before
master CI and must not run that commit's code. After master CI is green, `host_wait.host_targets`
renders every host package at the merge commit and at its first parent, and keeps the hosts whose
trees differ. It renders every shared package under `hosts/packages/` the same way. A host is a
target too when its rendered `nfpm.yaml` depends on a shared package whose render differs,
because that host's updater installs the new shared package (#6859). Before that rule, a
`homelab-tools` change landed `nothing-to-deploy` while every host was about to install it.
The comparison is per deb: a shared package with tools renders one deb per architecture, and a
host is a target only when its own architecture's deb or an `arch: all` deb differs
(`land_lib/host_shared.py`). `land_lib/host_shared.py:HOST_ARCHES` names each host's
architecture, and a test holds it equal to the hosts with a `package.yml`. A host it does not
name counts as installing every architecture's deb, so the landing waits on it. A change confined to the amd64 `homelab-tools` deb publishes nothing for daniel-pi,
so a landing that waited on it ended `deferred` (#11999).
When no host differs, the candidate is cleared and the landing ends
`nothing-to-deploy`. A render or snapshot that fails makes every host a target, so a failure
waits rather than skips.

A PR with host targets and no service tag deploys nothing in step 4. A PR that also rotates a
secret and leaves a copy of it stale still ends `needs-manual-apply`, and the output names each
host it did not wait on.

Step 5, `host_wait.wait_for_hosts`, queries Prometheus on loopback and then on the ClusterIP.
A host settles when `homelab_host_applied_info` equals or descends from the merge commit and
`homelab_host_reconcile_ok` is 1. A host the merge reaches only through a shared package settles
on `homelab_package_installed_info` instead, which `homelab-updater` writes for each other
`homelab-*` package `dpkg` holds: each such package's `sha` must equal or descend from the merge.
The builder rebuilds only the packages whose render changed, so the host package's applied
version stays at an ancestor, and a landing that read it ended `deferred` on every host (#12000). A `homelab_host_reconcile_ok` of 0 ends the landing
`deploy-failed` with cause `reconcile-held` and `next=operator`, and names the host's
`homelab-updater --clear-hold` command. The step queries
once before it waits, so a host that already settled never delays the landing.

It ends `deferred` in three cases:

- The host's package at the first parent ships no enable link for `homelab-updater.timer`. A host
  holds at best the first parent's package until the builder publishes this merge, so a link
  that arrives in this merge arms nothing until an updater run installs it. The operator starts
  the updater by hand with `systemctl start homelab-updater.service` as root on that host, once
  the agent's Prometheus shows `homelab_repo_published_info` at the merge commit. They then
  re-run the same `land.sh` command. daniel-box, daniel-server and the Pi ship the link, so
  this case reaches only the merge that first adds a link (#6218 added daniel-box's).
- The host's deadline is more than 45 minutes away. The deadline is the second updater fire
  after the wait's first query plus 10 minutes, read from the first parent's rendered
  drop-in. That query follows master CI going green at the merge, because no host can apply
  the merge before the builder publishes it. Counted from the merge instead, the deadline
  had passed before CI went green on 24 of 51 host deferrals in the 14 days to 2026-11-09.
  Each host also arms `homelab-updater-poll.timer`, which starts the updater within a minute of
  the publish on daniel-box and daniel-server and within 15 minutes on daniel-pi, so the poll's
  fires count too. The poll shortens the wait and never the deadline's allowance for the
  publish: an interval's second fire counts no sooner than 10 minutes after the first query
  (`land_lib/host_schedule.py:PUBLISH_S`), because the builder's timer, its build and the
  canary's gate all come before anything the poll can see. The deadline is about 21 minutes on
  daniel-box and daniel-server, and about 41 on daniel-pi.
- The host is still unsettled past its deadline. The line gives the host's last success
  timestamp.

Before it ends `deferred` in any of the three, it reads the builder's two series from
daniel-box's textfile exporter, `homelab_repo_published_info` and
`homelab_builder_unbuilt_since_timestamp_seconds`, the series `probe.py builder` prints. When
the builder's reason is not `ok`, `canary` or `no-green`, and no `homelab-<host>` version it publishes
is the merge commit or a descendant, no updater fire can apply the merge. The landing then ends
`unbuilt`, exit 75, naming the reason and the last version published for that host. Fix the
builder, then re-run the same `land.sh` command. During the builder outage of 2026-11-02, five
landings read `deferred` instead and hid it (#7024). An `ok`, `canary` or `no-green` builder that has
not reached the merge is lagging by design, so that landing stays `deferred`: the host wait runs
only after master CI is green at the merge, so a `no-green` predates it. A series Prometheus
does not report leaves it `deferred` too, because an unread source proves nothing.

A failing reason counts only from a builder run that fetched master after the wait's first
query, which follows master CI going green at the merge. An older run may have failed on an
ancestor that this merge fixes. Until a later run replaces that reason, the wait polls
`homelab_builder_fetch_timestamp_seconds` for up to `probe.py builder`'s fetch deadline, two
timer periods plus the unit's `TimeoutStartSec`. Past that deadline the reason stands.

## `nothing-to-deploy`

Decided from the PR's file list right after the merge, before any CI wait: a PR that reaches no
service tag, no plane a hand applies, no host package and no path outside documents and tests has
nothing to wait on. A PR that reaches a setup role is a path outside both, so it waits for master CI,
then ends `nothing-to-deploy` in step 4: the host package
applies the role, and the host wait covers a change to a host's package. So does any PR whose
bundle renders the same as its first parent's (*Which landings wait on promotion*). The one exception to the early
decision is a file list GitHub truncated, which is derived from the diff in step 4.

**A document under a role is not a manual apply.** A `.md` — a role's `CLAUDE.md`, a
`README.md`, one under `files/` — maps to no role and to no plane, because no playbook applies
prose. Landing PR #1696 ended `needs-manual-apply` for a role whose only changed file was its
CLAUDE.md, and asked for a full deploy of every role (issue #1701). `lib/role_paths.py:role_for` maps no `.md` to a role, and
`land_tags.quiet_paths` drops a `.md` under the setup plane before any diff is read.

**A role the PR itself registers is not one either.** Which tags exist is read at the MERGE
COMMIT (`land_tags.service_tags_at`), not from a checkout — a `containers_list` entry added by
the same PR is absent from the primary checkout until `homelab-checkout-sync` fast-forwards it.

**HISTORY —** `land.sh` used to report the new role as unregistered and ask for a full
`ansible/deploy.yml`. PR #1539 landed that way and `./scripts/deploy.sh --tags pihole-exporter`
deployed it a minute later (issue #1544).

## The annotation, and the Landings board

Every run sends one logfmt line to syslog on exit, under the `landing-annotation` tag: the PR, the
merge SHA, the verdict, and seconds spent in each phase — `wait_merge`, `wait_ci`, `deploy`,
`total`. `deploy` runs from master CI's answer to the end of the promotion wait. Four more
fields measure the queueing before the merge. `turn_wait` is the seconds the landing spent
waiting for the turn, a batch's run excluded. It counts every ask, including the one after
the landing gave the turn back for a rate-limit wait or a serial landing. `serial_wait` is the
seconds the landing waited in line for a serial landing to end, the wait the log closes with
`the serial landing ended after Ns`. `yield_wait` is the seconds a serial PR gave the turn
back to the drafts in the line, the wait the log closes with
`stopped yielding the landing turn after Ns`. It is the serial PR's own cost of the yield.
`drain_wait` is the seconds a serial PR held the turn while it waited for the verdicts of the
landings past their merge, capped at `queue_machine.DRAIN_S`. The four waits grow
with each poll of their wait. A landing that ends before its merge, such as `merge-conflict` or `pr-ci-red`, therefore
records the waits it made. `batch` counts the PRs that one run tested for a landing that took
the turn with a draft, its own included, so `1` means nobody stood in the line behind it.
`batched` is set for a landing that another landing's batch merged. It holds the seconds
from the start of the batch run that tested its head to its merge. `turn_wait` counts those
seconds too, so `turn_wait` less `batched` is the landing's queue wait, the measure
`probe.py queue-wait` reads (`docs/deploy/landing/landing-architecture.md`, *Queue wait*).
`turn_wait`, `batch` and `batched` are empty for a landing that never reached them;
`serial_wait`, `yield_wait` and `drain_wait` read `0`. The board's *Queueing over the range*
panel sums the four waits, and the *Landing phases* panel plots all four.
Neither shows `batched`, because it is a part of `turn_wait` and would count twice.

A landing that moves to a fresh checkout writes no line; the checkout's landing writes the
only one (`fresh.LEDGER_ENV`). That landing starts from its parent's ledger. Its `wait_merge`
and `total` add the parent's elapsed seconds (`Ledger.inherited_s`), and its three waits and
its `batched` start at the parent's. It also starts from the parent's merge, so a grading landing
stopped before its own first read of the PR still records `rerun`. A batch member whose grading moved to a fresh checkout therefore reads its
whole time from arm to merge. Its two merge budgets and its `LAND_DEADLINE` cap still count
from the checkout's own start, as they did before the line carried the parent's time.

**HISTORY — a fresh checkout's line before
[#10966](https://github.com/DanielH2018/server/pull/10966).** The checkout's landing carried only
the parent's `turn_wait`, so its `wait_merge` and `total` started at the checkout. A batch
member read `wait_merge=0` beside a full turn wait, and on 2026-12-03 the day's `turn_wait`
summed to 224% of its `wait_merge`
([#9667](https://github.com/DanielH2018/server/issues/9667)). For those days, the
`event=land_transition` lines below time each landing from its first ask to its merge.

**HISTORY — the GitOps tick's fields.** Lines written before H7.49a also carry `tick`, `lock`,
`holder` and `kick`, which described the GitOps deployer run that `land.sh` no longer starts.
Loki keeps them until about 2026-12-07, and no panel reads them.

Promtail ships it to Loki and the **Landings** Grafana board (Infrastructure folder) plots it, so
"sessions wait too long" is answered by the phase medians there rather than by memory:

```bash
uv run python scripts/diagnostics/probe.py loki-query '{job="syslog"} |= "event=landing" | logfmt'
```

Each state a landing enters writes one more line under the same tag,
`event=land_transition pr=<n> from=<state> to=<state> at=<epoch seconds> verdict=<v>`, and
rewrites the landing's state record, `/run/lock/homelab-land-line/<pr>.<uid>.state` on
daniel-box.
Only the last line names a verdict. A line into `queued` ends with `kind=<k>`, what the PR's
files are to the queue's rules. `land_lib/transitions.py`
holds the state names and the record's fields. A landing that hangs or dies therefore leaves its history: read it with

```bash
uv run python scripts/diagnostics/probe.py loki-query '{job="syslog"} |= "event=land_transition" | logfmt'
```

A landing that held the serial lock gives it up after its verdict line and then writes one
more line under the tag, `event=land_serial_released pr=<n> at=<epoch seconds>`. The lock
bars other landings' merges until then.

A landing that reads a `DEPLOY_HOLD` barring k8s and serial PRs writes
`event=land_hold pr=<n> at=<epoch seconds> hold=<why>` at each such read, for its own PR or
for a draft it would stack. No transition line names that bar, though it refuses a landing
in its turn, withholds the `next` grant and leaves a draft out of a batch.

A usage error annotates nothing. argparse raises before a `Landing` or a `Ledger` exists, so the
only line it could write is `pr=unknown verdict=aborted` — a row meaning "you typed the command
wrong" in the stream the board counts. The bash original annotated it because its EXIT trap was
installed before the argument loop, and the Python port reproduced that until issue #1304 measured
592 such rows in Loki's 744h window.
