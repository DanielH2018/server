# Landing architecture: an explicit state machine with property-tested invariants

The operator asked on 2026-11-27 for a landing pipeline that is robust, well defined and
optimised from start to finish, and that can be tested, maintained and extended. This page is
the target architecture and the plan to reach it in slices. `docs/archive/landing-speed.md` holds the
measurements that motivate it.

**Recommendation: split the landing's decisions into a pure core.** The core is two state
machines: one for a single landing, and one for the shared queue that the turn, the line, the
slots and the serial lock implement. Each is a pure transition function over a typed state.
Hypothesis drives both through random orders of events and checks named invariants on every
step. The GitHub, git, flock and cluster calls stay behind the `Tools` interface, and do only
what the core decides. Every safety rule, `DECIDED:` marker and operator ruling stays, and
becomes a named invariant with a test.

## Where each decision stands

- **Ruled, 2026-11-27: direct cutover.** The pre-merge loop is replaced in one slice, guarded
  by characterization traces and a differential test. No shadow mode runs beside it.
- **Ruled, 2026-11-27: the queue is distributed.** Each landing runs `schedule` over the
  tickets it reads, and the `flock` is the only mutual exclusion. A coordinator daemon may be
  added later as an adviser on order. *The queue: tickets over the flock* holds the
  comparison behind the ruling.
- **Ruled, 2026-11-27: a typed contract at each stage boundary,** and one read model, in
  place of one state machine for the whole change. *The cycle around the landing* holds the
  comparison.
- **Asked, 2026-11-27: use resources well at the landing bottleneck,** local runners
  included. *What a turn costs* holds the measurements and the answer.
- **Asked, 2026-11-27: the deploy UI tracks a change from state to state,** and its progress
  within a state. *The deploy UI reads the machine's state* holds the design.
- **Ruled, 2026-11-27: a serial PR yields the turn** while other landings stand in the
  line, for at most the first of its two merge budgets
  ([#10284](https://github.com/DanielH2018/server/issues/10284)). `queue_machine._yields`
  holds the rule, inside `schedule`.
- **Ruled, 2026-12-04: the turn is held to queue wait, not turn wait**
  ([#9667](https://github.com/DanielH2018/server/issues/9667)). A batch member's own CI run
  is not counted as waiting for the turn. *Queue wait* under *What a turn costs* holds the
  measure and the bar.

Slice 1 is built: `land_lib/transitions.py` writes the state and transition records.
Slice 2 is built: `land_lib/core/queue_machine.py` holds the turn's ordering decisions, which
`turn._wait` and `batch_members.choose` call. Slice 3 is built: those decisions serve the
turn by ticket, under *The ticket protocol* below. Slice 4 is built:
`land_lib/core/landing_state.py` holds `LandingState`, and `land_lib/core/landing_machine.py`
holds `step` for the merge wait. `merge.await_merge` is the driver: it carries out each
action `step` returns (`merge._perform`) and holds no decision. The characterization traces
in `scripts/deploy_tools/tests/land_merge/merge_wait_traces.txt` were recorded from the
polling loop the driver replaced, and the driver reproduces each one. Slice 5 is built:
`queue_machine.schedule` is the one function that decides who takes the turn, which drafts a
holder stacks and when a PR may merge, under *What `schedule` decides* below. Slice 6 is
built: `scripts/deploy_tools/land_replay.py` replays a window of transition records through
`schedule` to compare policies, under *How it is tested* below. Slice 8 is built:
`land_lib/verdict_map.py` lists the verdicts each state may end with, and each place a
landing ends checks its verdict against it. Slice 7 is built: `schedule` grants `next`, and
the landing that holds it starts its batch's run before its turn, under *The `next` grant*
below. Nothing else here is built. The milestone is
`Landing pipeline state machine`.

## What the pipeline is, validated against the code

Each fact names the symbol that holds it. The code read is master at the PR that rewrote
this section.

- **Size.** `land_lib/` holds 49 modules and 13,378 lines, `land_lib/core/` 6 more modules
  and 1,773 lines, and `land.py` 501. The pre-merge half is the largest: `turn` 791 lines,
  `batch` 671, `merge` 662, `slots` 624, `stale_base` 397 and `stall` 321.
- **The merge wait's state is one record, and the turn's state is still spread out.**
  `LandingState` holds the merge wait, `in_turn` included, and `merge.await_merge` only
  carries out the actions `landing_machine.step` returns. `Landing` still carries the turn's
  hooks as mutable fields. `turn.held` sets `give_back_turn` and `step_out_of_turn` while the
  landing holds the turn and clears them after (`turn.py:744`, `turn.py:788`), and
  `batch_members.landing_of` copies `holds_turn` and `turn_lost` onto a member's landing.
- **A batch member has two `Landing` objects in two processes.** The member's own landing
  polls its place in the line. The holder builds a second `Landing` for the same PR with
  `batch_members.landing_of`, which gives it `MEMBER_TIMEOUT_S` and a `step_out_of_turn` that
  waits without the turn, and runs the merge wait on it. The two processes exchange four
  answers, which `batch_members.answer` writes into the member's place:
  `line.MERGED`, `line.ALONE`, `line.SPLIT` and `line.CONFLICT`.
- **Outcomes are raised from 63 `die` calls in 15 modules and 16 `finish` calls in 6.**
  `land_lib/verdict_map.py` lists the verdicts each state may end with.
  `scripts/deploy_tools/tests/land/test_land_every_exit_names_a_verdict.py` checks that each
  exit names one.
- **The queue has an owner and an order.** Tickets in the line give arrival order, and
  `queue_machine.schedule` decides who takes the turn, which drafts a holder stacks and when a
  PR may merge. `slots._read` reads `DEPLOY_HOLD`, the no-promotion window, the slots and the
  serial lock, and `slots._take_serial` takes the serial lock only when `schedule` returns
  `TakeSerialLock`.
- **The turn is not a safety gate, by `turn.py`'s own docstring.** A landing that waits
  `merge_timeout` (5520 s) for the turn, or cannot reach `TURN_HOST`, goes on without it. It
  then merges under `stale_base.refuse_stale_overlap` alone. So "one landing between its CI
  run and its merge" is a goal the code approximates, not an invariant it holds.
- **Every rule that bars a merge fails open.** `live_limit.fail_open` carries the `DECIDED:`
  marker: a read that fails bars nothing. `slots._read` gives a failed read the value that
  bars nothing.
- **Four state machines drive the tests.** `SlotHolders`, `StallWait`, `TurnQueue` and
  `NextGrant` are Hypothesis `RuleBasedStateMachine`s over `slots`, `stall`, the turn's queue
  and the `next` grant. The `land`, `land_merge` and `land_deploy` suites hold 88 test
  modules, and most of the older ones build a `Fakes` object of scripted answers and assert
  the order of recorded calls. `merge_wait_traces.txt` pins the merge wait as recorded
  traces. No test models the line, the turn and a whole landing together.
- **`stall.step` is the shape the rest follows.** It is a pure decision over a frozen
  `Watch`, `stall.on_poll` performs the action it returns, and `StallWait` checks it. The
  merge wait and the queue now have it too. The decisions still outside `core/` are the
  turn's polling and handoff in `turn.py`, and the batch's stacking in `batch_stack.py` and its merging in `batch.py`.

## The defects of 2026-11-27 that the gaps between the pieces caused

`docs/archive/landing-speed.md` holds the day's measurements: the 123 landings of 71 PRs, the
wait for the turn and the serial lock, and the line that grew to 14. This section keeps the
three defects that motivate the state machines.

- A stale `turn_interrupted` flag threw away green batches
  ([#10507](https://github.com/DanielH2018/server/pull/10507), fixed).
- A turn holder waited on a failing check that could never pass
  ([#10525](https://github.com/DanielH2018/server/pull/10525), fixed).
- **A landing that steps out of the turn leaves the line**
  ([#10559](https://github.com/DanielH2018/server/issues/10559), fixed). `turn.held`'s
  `step_out` asked for the turn back with no draft, and `line.Place` drops the line for a
  place with no head. No holder could stack that landing, so it could only win the turn by
  polling first. `step_out` now asks with `Landing.line_head`, the draft's head until the
  PR is marked ready.

The third is the starvation the measurements showed, and its cause is not the polling race
alone. #10465 and #10449 both stepped out at about 16:09 for the serial landing. Each then
waited 5520 s outside the line and went on without the turn. Fourteen landings took the turn
during #10465's wait, and twelve of them had arrived after it. Those two waits are 3.1 h of
the day's 9.4 h of turn wait. #10472 arrived at 17:05, never stepped out, stood in the line
and was merged by a holder's batch after 2670 s. Twenty-seven landings stepped out for a
serial landing that day.

#10482 also waited 5520 s, for a different reason. It is a serial PR, so it stood in the line
and no batch may carry it.

## The target shape

```text
land_lib/
  core/                      pure: no I/O, no clock, no sleep
    landing_state.py         LandingState: one frozen record of the merge wait
    queue_state.py           Place, QueueState, Grant: the queue as one landing reads it
    landing_machine.py       step(LandingState, Observation) -> (LandingState, [Action])
    queue_machine.py         schedule(QueueState) -> [Grant]: order, batches, serial rule
    invariants.py            each named invariant as a predicate over states
  driver.py                  loop: observe through ln.tools, step, execute, log the transition
  sim/                       replays recorded arrivals through the core to compare policies
  (every other module)       keeps its I/O; its decisions move into core/
```

The core decides and `Tools` acts. A decision such as `rejoin the line`, `merge this head` or
`give the turn back` becomes an `Action` value the core returns. The driver carries each one
out through `ln.tools`, which already puts every process boundary behind one faked interface
(`_land_fakes.py:build_tools`), and reports what came back as an `Observation`. No I/O layer
is added: a `github.py` that only renamed `Tools` would fail the deletion test.

`scripts/deploy_tools/tests/land/test_land_imports.py` requires its `MODULES` list to equal
every module under `land_lib/`, those in `core/` included. It names the members of `core/` in
`CORE`, and refuses a module there that imports anything but its siblings and the stdlib
modules in `PURE_STDLIB`.

## The landing state machine

One landing moves through these states. A verdict is reachable only from the states that list
it. `verdict_map.ENDS` is that list, with one row for each state. `verdict_map.check` warns
`UnlistedVerdict` when a landing ends with a verdict its state does not list, and the landing
keeps its verdict. Three places call it: `pipeline.run` for an end a phase raises, and
`land._refuse_unstarted` and `handoff._stopped` for the two ends in HandedOff. The test suite turns the warning into a failure, so each test that runs a
landing checks the list.

```text
Armed ─► OwnRun ─► Queued ◄────────┐
  │        │         │  ▲          │
  │        │         │  └ Yielded ◄┤   (rate limit, serial landing)
  │        │         ├◄► Ahead     │   (the `next` grant: its run starts early)
  │        │         ▼     │       │
  │        │      Holding ─► Testing ─► Proving ─► Merging ─► Merged
  │        │         │          │                     │          │
  │        │         │          └ Split               └ Rejoining┘ (master moved)
  │        │         └─► NoTurn ──────────────────────► Merging
  │        ▼
  └─► HandedOff          Merged ─► Resolving ─► MasterCI ─► Promoting ─► HostWait ─► Grading
```

Each state, and the code that implements it:

- **Armed.** `pr_lock.take`, then `merge.arm_merge`. The refusals are `landing-live`, a closed
  PR, the author rule, a stray closing keyword, a private repository, the landing policy and
  changes requested.
- **HandedOff.** Three paths end this process and continue in another:
  `fresh.LandFresh` before the merge, `fresh.GradeFresh` after it, and `turn.HandOver`, which
  passes the turn's locked descriptor. A fourth, `handoff.land_through_unit`, makes the whole
  landing a client of a lander unit. The verdict is the other landing's.
- **OwnRun.** A PR opened ready has a CI run of its own, and its landing polls that run
  outside the turn (`merge.await_merge`, before its first `ask`). A draft skips this state.
- **Queued.** The landing waits in `turn._wait`. A draft with no CI run stands in the line,
  where a holder can stack it, and so does a draft back from a step-out. A green ready head,
  and a landing that lands alone, hold a place with no head, which no holder stacks.
- **Ahead.** A draft in Queued that holds the `next` grant and started its batch's run on the
  holder's tip (`batch_ahead.start_ahead`). It keeps its place and its ticket, and leaves for
  Holding, NoTurn or Merged as Queued does. It goes back to Queued when it drops that run
  before its turn and starts no other.
- **Holding.** `turn._wait` returned the lock. `slots.refuse_before_run` runs, then
  `batch.form`.
- **Yielded.** `Landing.without_turn` gives the turn back for a rate-limit wait, for a live
  serial landing, or for a serial PR's yield to the line (`Rule.YIELDS`), and asks for it
  again afterwards.
- **Testing.** One CI run covers a tree stacked on a known base: the batch's run on
  `queue/<pr>` (`batch_github.await_run`), or the PR's own run.
- **Split.** A batch that is not green. The holder's own run decides whether the members go
  back to the line or land alone (`batch._settle`).
- **Proving.** After a green batch each PR is labelled and marked ready, and its own run skips
  every job but still has to report the required checks. #10465 spent 210 s here.
- **Merging.** `slots.refuse_before_merge`, the pin gate, `stale_base.batch_tested` or
  `refuse_stale_overlap`, then `merge._merge_directly` pinned to the head.
- **Rejoining.** `stale_base.rejoin_line` and `rejoin_in_turn` convert the PR to draft and
  update its branch, and `merge._start_run` stands it in the line again.
- **NoTurn.** The wait for the turn timed out, or `TURN_HOST` did not answer. The landing
  updates the branch of a head with no CI run, marks its draft ready and merges under the stale-overlap
  rule.
- **Resolving.** Step 1: `classify.resolve`, the stale-code check, `classify.classify` and
  `classify.shortcut_if_nothing`, which ends a PR that reaches nothing `nothing-to-deploy`.
- **MasterCI, Promoting, HostWait, Grading.** Steps 2 to 5 of `pipeline._STEPS`.
  `slots.held` holds a landing slot from step 2 to the verdict. MasterCI ends `ci-red`,
  `ci-timeout` or `ci-unproven`. Promoting ends `deploy-failed`, `deferred`,
  `needs-manual-apply` or `nothing-to-deploy`. HostWait ends `deploy-failed`, `deferred` or
  `unbuilt`. Grading ends `settled`, `intended-outage`, `unhealthy`, `deferred` or
  `needs-manual-apply`.
  `refused` ends any state, because a read that fails ends the landing wherever it runs.
- **Verdict.** Terminal. Exactly one for each landing, from `outcome.Verdict`, recorded once.

The target changes four things in this machine:

- **One record holds the state.** `LandingState` replaces the three copies of whether the
  landing holds the turn, the 18 locals and the flags such as `turn_interrupted`. Testing records the tested
  tree and its base.
- **Queued always has a place.** Every waiting landing holds a ticket, and Yielded keeps it.
- **A batch member is one machine, not two objects.** The line's answers are the messages.
  The holder sends `tested on base B` and `merged`, and the member's machine receives them.
- **NoTurn is a named transition with a bound.** It stays, because the turn is not a safety
  gate. The machine lists what a landing in NoTurn may and may not do.

## The queue: tickets over the flock

The queue owns the shared resources: the turn, the line, the slots and the serial lock. One
pure function, `schedule`, decides who gets what. The `flock` files stay as the storage and
the only mutual exclusion, because a dead process still releases its lock.

### The ticket protocol

- **Every waiting landing holds a ticket.** The ticket is the time the landing first asked
  for the turn, read from the turn host's clock and written once into its place. A landing
  with no draft to stack holds a place too, marked so that no holder stacks it.
- **A landing tries the lock only when no fresh ticket is older than its own.** The stand that
  refreshes a landing's place also returns every other fresh ticket, of either UNIX user, and
  `schedule` reads them. A landing on another host runs one ssh command for each poll
  (`turn._OneSession`). The command stands and prints the tickets, then waits for the
  landing's local `schedule` to write `try` before it tries the `flock`.
- **A holder stacks the oldest drafts**, in ticket order.
- **A single-task landing goes ahead of a bulk one.** A landing whose PR is a fan-out batch's,
  or comes from the branch that started its milestone, stands in the bulk lane
  (`land_lib/lane.py`), and its place holds `@bulk` after its ticket. A PR that joined a
  milestone only because it closes one of its issues stays single-task. `queue_machine.order` ranks a bulk place as if it had asked
  `BULK_BEHIND_NS`, one hour, later than it did. A single-task landing therefore takes the
  next free turn ahead of every bulk landing that asked less than an hour before it, and a
  bulk landing waits at most that hour longer than its ticket alone would make it. A serial
  PR stands in the single-task lane whatever its branch, so it keeps the place it asked for.
  A single-task holder stacks no bulk draft, so its batch stays small, and a bulk holder
  stacks either kind. A landing on older code reads the ticket and ignores the mark.
- **A landing that steps out keeps its ticket.** It leaves its place for the wait, so no
  landing defers to it and no holder stacks it. When its wait ends it writes the same ticket
  back, and it is the oldest ticket again.
- **A place a landing on older code wrote holds no ticket**, and reads as older than every
  ticket. Such a landing defers to nobody, and no landing on newer code starves it.
- **No lock guards the tickets.** Each place is written by an atomic rename. Two landings
  that both read themselves as oldest both try the `flock`, and it admits one.

### Failure cases

- **A waiter dies.** Its ticket stays fresh for `FRESH_S` (120 s), and younger landings defer
  to it for that long. The turn stays free for at most `FRESH_S` plus one poll, 150 s. Many
  waiters that die together cost the same 150 s, because their tickets go stale together.
- **The holder dies.** The kernel releases a lock taken on daniel-box. A lock daniel-server
  holds through ssh is released when its session ends, which a dead process on a live host
  causes at once.
- **daniel-server vanishes while it holds a lock.** Nothing releases the lock. sshd on
  daniel-box reads `clientaliveinterval 0` and `tcpkeepalive no`, so it never probes the
  client, and the remote script blocks on its stdin for good
  ([#10560](https://github.com/DanielH2018/server/issues/10560)). Tickets neither cause this
  nor fix it. A heartbeat on the session's stdin fixes it.
- **daniel-server loses ssh to daniel-box.** The waiter can neither refresh its ticket nor try
  the lock. `turn._wait` already ends such a wait and the landing goes on without the turn.
  Its ticket goes stale within `FRESH_S`.
- **A live waiter polls slower than `FRESH_S`.** It reads as dead and a younger landing takes
  the turn. Order is lost for one grant. Safety is not, because the `flock` decides.
- **Landings on older code.** A landing that started before the change waits for up to
  `merge_timeout` without a ticket and without deferring. Order is partial for that long.

### The prototype's answer

A pure model of the turn and the line, with a Hypothesis `RuleBasedStateMachine` over it, is
on branch `claude/landing-queue-model`. It is not wired to the code. Its rules are an arrival,
a burst of arrivals, a poll interval, a release, a step-out and a death.

- Under the rules the code follows, Hypothesis finds a landing that a later arrival
  overtakes, and a scripted trace reproduces #10465: a landing that stepped out is stacked
  by no holder.
- Under tickets no landing that can use the turn is overtaken, in 300 runs of 40 steps.
- Under tickets the turn is never free for longer than `FRESH_S` plus one poll after the
  latest of a release, a death and the waiter's own return.

So slice 3 is worth building, and its first part is the fix for
[#10559](https://github.com/DanielH2018/server/issues/10559).

One interaction needed a ruling before slice 3 lands. A serial PR that holds the turn waits
there up to `DRAIN_S` for the landings past their merge. Under the race it wins the turn
rarely. Under tickets it wins in its order, and every landing behind it waits. The operator
ruled on 2026-11-27 that the serial PR yields the turn while the line holds a landing
([#10284](https://github.com/DanielH2018/server/issues/10284)), which removes that wait for
the drafts in the line. `queue_machine._yields` owns the rule.

### What `schedule` decides

`schedule(QueueState) -> [Grant]` is pure. A `QueueState` is the queue as one landing has
read it, and a fact the landing has not read is `None` there. `schedule` answers by what
the landing asks for:

- **The turn** (`Asks.TURN`, from `turn._wait`). A `Turn` when no fresh place ranks before
  the landing's own (`order`).
- **The members of a batch** (`Asks.MEMBERS`, from `batch_members.choose`). A `Stack` for
  each draft to stack, in `order`, up to `MAX_STACKED` PRs with the holder's own. A
  serial PR stacks nothing and is stacked by nobody, and a single-task holder stacks no
  bulk draft. A holder that started its run under
  the `next` grant gets a `Keep` instead, while master's tip holds the tree that run was
  stacked on.
- **The `next` grant** (`Asks.NEXT`, from `batch_ahead.start_ahead`). A `Next` for the oldest
  draft outside the holder's batch, while a run fits under the cap on concurrent jobs.
- **The merge** (`Asks.MERGE`, from `slots._ask`). A `Merge`, or the `Barred` of the first
  rule that bars it: the hold, a serial PR's yield to the line, a live serial landing, a
  landing past its merge, or the no-promotion window. A `Barred` names what clears it, and
  `slots` waits or refuses by that.

`schedule` asks for a fact it needs with a `Read`, or a `ReadKind` for one draft's files,
and the landing reads it and asks again. A landing therefore reads only what a rule needs,
in the order the rules need it. A serial PR that may go on gets a `TakeSerialLock`: the
landing takes the lock, records who holds it, and asks again. `MAX_STACKED`, `SLOTS` (D10)
and `DRAIN_S` stand beside `schedule`, each with its `DECIDED:` marker. The serial ruling of
2026-11-19 is `live_limit.SERIAL_PATHS`, which decides a PR's `Kind`; its marker stays there,
because the pure core cannot import the pins the rule reads.

### The `next` grant

One waiting draft at a time starts its batch's CI run before the turn frees, so the run
overlaps the holder's run and merges. This is the pipelining of slice 7.

- **The holder publishes its tip.** The landing that holds the turn writes the commit its
  run tests into `tip.<uid>` beside the line, with the PRs whose merges make that commit's
  tree (`next_grant.publish`). For a batch the commit is the tip of `queue/<pr>`. For a
  holder with no batch it is the PR's head, once the turn updated the branch from master.
  A holder whose branch needed no update publishes its head when master's tip is that
  head's ancestor (`stale_base.update_for_run`). The holder publishes no commit when it
  takes the turn and when it gives the turn up. When its batch is red, it writes `red` in
  place of the commit (`next_grant.RED`) until it publishes its own run's commit.
- **`schedule` grants `next`** to a draft when the holder published a tip, no fresh place
  outside the holder's batch holds an older ticket, the PR is not serial, and the jobs in
  flight plus one run's peak fit under `queue_machine.JOB_CAP`. An older place whose head
  conflicts with the tip withholds nothing (*A front draft that conflicts*, below). The
  landing reads the tip
  with one operation on the line, and counts the jobs with three GitHub calls and one more
  for each live run (`next_grant.jobs_in_flight`). A read that fails grants nothing.
- **A run that may still create jobs counts as its peak.** GitHub lists a job only once its
  run has created it, and a run's second wave of legs starts 100 to 130 s in. So
  `queue_machine.run_jobs` counts a run younger than `RUN_FANOUT_S` as `RUN_PEAK_JOBS`, and
  an older one as the jobs it has not finished. The holder's own run counts as a peak too
  while GitHub lists no run for the tip, because the holder publishes the tip as it opens
  the pull request.
- **The grant is a second `flock`,** `homelab-land-next.lock` beside the turn's. The granted
  landing takes it, stacks its own head and the drafts behind it on the holder's tip, and
  opens the batch's pull request. The body names the batch it is stacked on, so the run
  stacks those heads first (`tested_tree.py stack-batch`).
  Once its run has started, the granted landing's state record reads Ahead, which is how
  the deploy UI names the landing that holds the grant.
- **The landing that holds `next` merges nothing.** The grant ends with its wait for the
  turn (`turn._wait`), before any merge call. `schedule` also bars the merge of a landing
  that asks while it holds the grant (`Rule.NEXT`), and `slots.refuse_before_merge` refuses
  it.
- **Before the turn, it drops a run on a red batch.** The granted landing reads the
  holder's record on each poll. `schedule` answers `Drop` once the record reads `red` or
  names a commit other than the one the run was stacked on. Either means the holder's batch
  turned red: `red` until the holder publishes its own run's commit, and that commit after.
  A holder whose head is behind master with no path moved never publishes its own commit,
  so `red` is the only record that drops its run before the turn. The landing cancels the
  run's CI runs (`batch_github.cancel_runs`), deletes its branch, gives the grant up and
  asks for it again on the same poll. A record that names no commit keeps the run, because
  a holder writes none when it gives the turn up after its merges.
  A cancelled run reads as no verdict for its commit, never as red
  (`ci_verdict._CI_NO_VERDICT_CONCLUSIONS`), and nothing waits on that commit once its
  branch is gone.
- **With the turn, it keeps the run or stacks again.** `schedule` answers `Keep` only while
  master's tip holds the tree the run was stacked on: every PR ahead merged, and nothing
  else did. The batch then merges on that master commit as any batch does. A red batch
  ahead, a member of it that did not merge, and a merge from outside the turn each leave
  another tree. The landing then cancels the run's CI runs, deletes its branch and forms
  its batch on the master of its turn. A run with members is also dropped when the
  landing's code lags master, so a member still merges under the code that admitted it.
  A landing that goes on without the turn cancels the run the same way. A kept run is
  never cancelled: `await_ci` can read it green while its gate job is still queued, and
  that job writes the members' tested-tree records.
- **A stale tip costs a run, never a merge.** A holder that dies leaves its record behind
  until the next holder takes the turn. A run stacked on it fails the `Keep` rule.

#### A front draft that conflicts

The operator ruled on 2026-12-04 that a younger draft takes the `next` grant when the front
draft's head conflicts with the holder's batch, and in no other case. The front draft is the
oldest ticket outside the holder's batch. A younger draft's early run is kept only if
master ends at the commit it stacked on (`batch_ahead._kept`), and that depends on what the
front draft does in its own turn:

| The front draft cannot use the grant because | It then | A younger draft's early run is |
|---|---|---|
| its head conflicts with the holder's batch | most likely ends `merge-conflict` and merges nothing | kept |
| it is a serial PR, or its files could not be read (`NextRule.LANDS_ALONE`) | lands alone and moves master | wasted, a run's peak of CI jobs under the cap of 20 |
| its run failed to start `START_TRIES` times for another reason | tests in its turn and moves master | wasted |

- **The conflict is its own fact.** `batch_ahead._start` tells a head that does not merge
  onto the tip (GitHub's 409 on the stack) apart from a start that failed for any other
  reason, a GitHub error included. Only the conflict is recorded as
  `FailedStart.conflict_tree`, which withholds the draft's own grant at once
  (`NextRule.CONFLICTS`). It is also written beside the line as `<pr>.<uid>.conflict`, which
  every landing's stand reads as `Place.conflicts_on` for that place's head only.
- **`schedule` passes over a place that conflicts on the tip.** `queue_machine._next` leaves
  out of the older-ticket rule a place whose `conflicts_on` is the commit the holder
  publishes. A record on an earlier tip stands for nothing. One draft holds the grant at a
  time, under the same job cap, so the oldest draft behind the conflicting ones is granted.
- **The front draft keeps its ticket.** Tickets still decide the turn, and the grant still
  merges nothing (`invariants`). `land.sh --status` shows the front draft's reason, which
  names the conflict, and the younger draft in Ahead.
- **The front draft does not spend a turn on the conflict.** Before each try of the turn,
  a draft with a conflict on its head reads master's tree (`batch_ahead.refuse_conflict`).
  Once master holds the tree of the tip it conflicted with, the holder's batch has merged.
  The landing then confirms the conflict with a merge onto master's tip, and ends
  `merge-conflict` before it takes the turn, the verdict the turn's branch update would
  have reached. A failed read, a tree that differs or a head that merges lets it take its
  turn as before. The holder can free the turn between a poll's read of master and that
  poll's try of the lock, so `batch.forming` runs the same check once more as the turn's
  first step. That costs the turn one read and one merge, before the branch update and
  before the draft's own CI run. On 2026-12-03, 11013's turn spent up to 46 s to reach
  the conflict its log had named while it waited
  ([#11354](https://github.com/DanielH2018/server/issues/11354)).

The deliberate changes of behaviour are these. A draft's batch run can start while another
landing holds the turn. Every draft holder writes its record beside the line at its take,
at its run's start and at its end. A batch's pull request no longer says its landing holds
the turn. Nothing about the turn, the hold, the soak or the verify step changes: every merge
still happens in the turn, behind `slots.refuse_before_merge` and `stale_base.batch_tested`.

### Who runs `schedule`

Three designs can own the queue. The invariants hold under each.

- **Distributed.** Each landing runs `schedule` over the tickets it reads. The landing that
  holds the `flock` is the only one that acts, so it is the coordinator for its turn, and the
  next coordinator is the oldest ticket.
    - For: no host unit and no process to keep alive. A dead holder is replaced by the next
      poll. Every landing runs its own code from its own checkout, so the fresh-checkout
      re-run keeps working.
    - Against: a grant waits for the next poll, 15 s on average. A policy that needs two
      landings to agree, such as pipelining, needs one more lock file and one more shared
      file. The queue's history is spread over the landings' logs.
- **A coordinator daemon** on daniel-box owns the queue, and each landing asks it for grants.
    - For: one process holds the queue, so the model and the code have the same shape, and
      one log holds every grant. Grants are pushed, with no poll gap. Pipelining and
      priorities are decisions inside one loop.
    - Against: a host unit with a restart policy. It runs one version of the landing code,
      and that code changed often enough on 2026-11-27 for 54 landings to re-run from a fresh
      checkout. The daemon must restart on each change without losing the queue, or start a
      worker from a fresh checkout for each batch. A landing needs a path for when the
      daemon does not answer.
- **A hybrid:** the daemon while it answers, the distributed queue when it does not.
    - It is safe only if both modes take the same `flock`. A landing that cannot reach a
      daemon that is alive would otherwise merge beside the landing the daemon granted. The
      daemon is then an adviser on order, and the `flock` and the tickets are still the
      mechanism.
    - It costs both implementations, and the fallback is the one that runs least. A path that
      rarely runs is where a defect stays hidden.

**Ruled, 2026-11-27: distributed, with `schedule` kept pure and the `flock` as the only
mutual exclusion.** That is the hybrid's fallback, built first and used always. A daemon can
be added later as an adviser on order, and adding it changes who calls `schedule`, not what
`schedule` decides. The replay simulator (slice 6) measures whether the poll gap and
pipelining are worth a daemon before one is built. Over 2026-11-28 from 14:52 to 21:00 UTC,
pushed grants cut the median time from a landing's first ask to its merge from 541 s to
431 s, by removing a poll gap of 333 s. Slice 7 has the figures for pipelining, from
2026-12-10 UTC, where it cut neither the turn wait nor the median. Pushed grants on
2026-11-28 and pipelining on 2026-12-10 each moved the ninetieth percentile by less than 3%.

## Invariants

Each invariant is a predicate in `core/invariants.py`, and the Hypothesis state machines check
every one after every step.

- **Tested-tree merge.** The tree a merge makes equals a tree a green run tested, or master's
  own run tests it. Held by `merge._merge_directly`'s `sha` pin, `stale_base.batch_tested`,
  `stale_base.refuse_stale_overlap` and `scripts/dev/tested_tree.py`, and for a run started
  under `next` by `schedule`'s `Keep`. It would have caught #10368.
  `invariants.merge_makes_a_tested_tree` is the predicate for a batch's merges.
- **Next merges nothing.** The landing that holds the `next` grant makes no merge, and
  starts a run only while it fits under the job cap. Held by `schedule`'s `Rule.NEXT` and
  by the grant's end in `turn._wait`. `invariants.next_holder_merges_nothing`
  and `invariants.run_fits_under_the_cap` are the predicates, and the machine in
  `scripts/deploy_tools/tests/land_merge/test_land_next_grant.py` checks all three.
- **One holder.** At most one landing that holds the turn is in Holding, Testing, Proving or
  Merging. Held by the `flock` in `lib/flock.py:lock_file`. A landing in NoTurn is outside it by design.
- **Serial alone.** A serial landing merges only when no other landing is past its merge, and
  no landing that moves a bundle merges while it is live. Held by `schedule`, unless one of
  the reads behind it fails. `invariants.serial_merges_alone` is the predicate, and the
  queue's state machine checks it at every merge.
- **Holder progress.** Holding never waits on a condition only a push or a re-run can change.
  No single check holds it. Five bounds approximate it: `stall.step`, `stuck_checks`,
  `failing_checks.find`, `batch_github.RUN_TIMEOUT_S` and `queue_machine.DRAIN_S`. It would have caught
  #10525 and #10288.
- **No discarded proof.** A green Testing whose base is still master's tip ends in Merging,
  never Rejoining. Held, since #10507, by the `batch_tested` read before
  `rejoin_in_turn` in `landing_machine._on_tested`.
- **No starvation.** A Queued landing reaches Holding within the tickets ahead of it times
  the bound on a turn, or ends with a named reason. Nothing holds it. The only bound is
  `merge_timeout`, after which the landing leaves the queue.
- **One verdict.** Every landing ends in exactly one verdict, and only from a state that
  lists it. `pipeline.run` and `test_land_every_exit_names_a_verdict.py` hold the first half.
  Nothing holds the second.
- **Conservation.** Every place in the line belongs to a live Queued landing, and every answer
  goes to a landing that can read it. Held in part by `line._op`'s `FRESH_S` rule and
  `Place.leave`. The fix for #10559 adds a case it must cover: `merged`, answered while a
  landing waits to take the turn back.

## How it is tested

- **Transition tables.** Each state's `step` has a table of cases it must accept and cases
  it must refuse, in the repo's red-proof pattern. An executable table is how a refusal rule
  converges under review.
- **Queue model, stateful.** The prototype's machine, extended with CI green or red, a
  conflict, master moving, a rate limit, a serial PR and `DEPLOY_HOLD`. It checks every
  invariant after every rule. Each machine has a coverage test, as `SlotHolders` has, so a
  generator that never fills a queue fails.
- **Characterization traces of the code being replaced.** Before the cutover, Hypothesis
  generates scenarios, and the `Fakes` harness records the call trace `await_merge`, `batch`
  and `turn` produce for each. The replacement must reproduce every trace, except for the
  deliberate changes its slice lists. The cutover is direct, so these traces and the
  differential test are its whole guard.
- **Differential test of the driver.** The same random scenario drives the real driver over
  faked I/O and the pure model. The test asserts both produce the same action trace. That
  ties the code that ships to the model the properties checked. The driver and the model
  both run `step`, so the two agree on a changed transition, whether the model takes its
  answers from the driver or from the scenario. The side that does not run `step` is the
  recorded trace. Over the corpus the test therefore asserts three things agree: the
  driver's calls equal the recorded trace, and the model returns the actions the driver
  carried out
  (`test_land_merge_wait_machine.py::test_the_driver_and_the_model_take_the_actions_the_recorded_wait_took`).
  It fails on a changed transition and on a driver that skips, adds or reorders an action.
  A fresh Hypothesis scenario has no recorded trace, so there the test holds the driver to
  `step` alone.
- **Replay simulation.** `scripts/deploy_tools/land_replay.py` reads a window's transition
  records from Loki, both hosts' at once, and `land_lib/sim/simulator.py` replays them through
  `schedule` under each policy in its `POLICIES`. The policies are tickets with batches of 6
  and of 4, the race, grants a daemon pushes, pipelining with and without the cap on
  concurrent jobs, and serial-last, which orders a serial PR behind every other landing in
  the line. Each landing carries the `Kind` its line into `queued` names, so a holder stacks
  no serial draft, and the replay asks `schedule` for each holder's merge to decide a serial
  PR's yield to the line. A serial landing takes the replay's serial lock with the turn and
  holds it past its merge for as long as its record ran to its verdict, and a holder whose
  merge that lock bars gives the turn back until it frees. Every replayed merge is past its
  merge for as long as its record ran to its verdict, and a serial holder whose merge finds
  one waits in the turn until the last of them reaches its verdict. As `slots._wait_out`
  does, it waits `queue_machine.DRAIN_S` at most, and past that the landing is refused and
  gives the turn back unmerged. The tool also replays the landings that started up to
  `TAIL_S` before the window, so a serial landing still running at `--since` bars the
  window's first landings, and counts none of their figures. A holder that merged its
  PR keeps the turn in `merged` while it merges its batch's members. The replay keeps each
  replayed batch's holder in the turn for the window's mean time a member took, once per
  member, because a policy changes which members a batch holds. A red batch splits where
  its holder's record shows Split (`sim/records.py:Ask.split`). Its members then stand in
  the line with their tickets, so a member withholds the `next` grant from a younger draft.
  When the holder gives the turn back, they stand there as drafts again if its own run was
  red, and land alone otherwise, as `batch._settle` answers them. The replay asks
  `schedule` the rules a draft must pass to join a batch before a `next` grant and before a
  stack, with the hold the record shows (`sim/records.py:holds`). A landing that waits
  again after a step out of the turn asks for no `next` grant.
  Each landing polls at the spacing its record shows (`sim/records.py:Landing.poll_s`),
  because a poll that reads the jobs API runs longer than `MERGE_POLL_S`. Its wait reaches
  `merge_timeout` at the poll `turn._wait` counts it at. The tool also reads the
  window's GitHub Actions runs, and a policy under the job cap counts every one of them but
  a batch's, as the landing counts every workflow's runs before a `next` grant
  (`scripts/deploy_tools/land_lib/sim/jobs.py:actions_jobs`). A landing that hands off
  reads as one landing with the fresh
  checkout's landing that continues it (`sim/records.py`). Each row reports the total turn
  wait and its percentiles, the percentiles of each landing's time from its first ask to its
  merge, the merges an hour, the peak of concurrent CI jobs and the poll gap. The time to the
  merge is the figure to compare. The turn wait counts a landing's time under the `next`
  grant until it takes the turn, as `turn._wait` counts its polls in Ahead. Pipelining starts
  a landing's run before its turn, so its gain shows in the time to the merge. It cuts the
  turn wait only where it changes which batches form and when they take the turn.
  The first line says whether the policy that ran reproduces the `turn_wait` the Landings
  ledger recorded for the window's landings, within 10%. A policy change is compared before
  it is built. Serial-last needs each landing's `Kind`, which the records do not carry
  ([#10734](https://github.com/DanielH2018/server/issues/10734)).
  [#10522](https://github.com/DanielH2018/server/issues/10522) and
  [#10521](https://github.com/DanielH2018/server/issues/10521) can be evaluated the same way.

## The cycle around the landing

A change passes eight stages. The landing is the sixth.

1. **Intake.** `findings.py next` and `claim`. The state is the issue and its `Claim:`
   comment.
1. **Isolation.** A worktree from `EnterWorktree` or the desktop app. Nothing refuses a
   second session; `session-health.py --sessions` advises.
1. **Implementation.** A session, or a fan-out batch (`fanout.py place launch`) with its
   review phase. A batch's state is in its run manifest.
1. **Local checks.** `prek`, `repo_guards.py` and `uv run pytest`. Nothing records that they
   ran.
1. **Pull request.** A draft, which runs no CI until its turn (D9).
1. **Landing.** `land.sh`. Its outputs are the `VERDICT:` and `LAND-RESULT:` lines.
1. **Deploy.** `promote`, Flux, the soak and the health gate, which the landing waits on.
1. **Close-out.** The issue closes on merge. The claim, the milestone and the worktree are
   retired by `findings.py`, a workflow and the worktree pruner.

Four facts about the cycle bear on the design:

- **A change takes 1.7 landings.** A landing that ends `pr-ci-red`, `merge-conflict` or
  `deploy-failed` sends the change back to implementation. Twenty-four of the day's 90
  verdicts did. A draft gets its first CI verdict at its turn, after its wait.
- **Prose carries most hand-offs.** The fan-out lands its batches through
  `fanout_lib/land_result.py`, which reads `LAND-RESULT:`. A session moves from stage to stage
  on a sentence in `CLAUDE.md` or a skill: run the guards before the PR, land after the PR,
  verify the change, release the claim.
- **Two stages keep the same fact separately.** `land_result.py` restates the verdict words of
  `outcome.py`. A claim and a PR's `Closes #N` both say who is working an issue, and the claim
  outlives the close.
- **Arrivals come in bursts the landing does not shape.** Eleven landings started between
  16:05 and 16:06. Nothing upstream reads how deep the landing queue is before it starts more
  work.

`scripts/dev/pipeline_timeline.py` already joins the stages of each merged PR into five gaps,
from issue to done. It is the measurement the cycle has.

### Two ways to widen the design

- **One machine for the change.** A state machine from issue to done, with the claim, the
  batch, the PR, the landing attempts and the close-out as its states.
    - For: one record answers where a change is and what it needs next. The loop back
      from a failed landing becomes a transition a tool makes. Close-out cannot be skipped.
    - Against: the implementation stage is a Claude session, which no tool observes except
      through its commits and its PR, so the machine can gate that stage's exit and nothing
      inside it. The machine needs a store keyed by the change. That store is a sixth copy of
      the state unless it replaces the claim comment, the run manifest and the verdict
      record, which are the tools every live session uses. Each stage has a different
      owner, so one machine has many owners or one very large module.
- **A typed contract at each stage boundary, and one read model.** Each stage keeps its
  owner and its own machine. What crosses a boundary is a typed value a tool emits and the
  next tool reads.
    - **Out of the landing:** `LAND-RESULT:` gains a `next=` field from one table in
      `outcome.py`, verdict to next action: done, re-run, wait for a named source, fix and
      re-run, or the operator. The fan-out reads the field instead of restating the verdicts,
      and a session reads it from `cc-wait land`.
    - **Into the landing:** a draft joins the line with a recorded pre-flight result for its
      head ([#10521](https://github.com/DanielH2018/server/issues/10521)). The result is
      advisory: ADR-0032 replayed 19 hosted-red runs on the host, and the host read some
      green for four separate causes. A red result still names a PR before it costs a turn.
    - **Back to implementation:** the fan-out's launch gate reads the depth of the landing
      queue, so a deep queue slows new batches.
    - **One read model:** `pipeline_timeline.py` gains the landings for each PR and the time
      each failed landing cost, fed by the transition log of slice 1.
    - For: each piece is a small change in one tool with one owner, and each removes a prose
      hand-off or a second copy. The landing's machine does not wait for any of them.
    - Against: no single record says where a change is. The read model answers that after
      the fact.

**Ruled, 2026-11-27: the contracts.** They reach the three losses the day's data shows:
failed landings found late, the retry loop run by hand, and bursts. One machine for the
change adds a store and a migration of the claim and fan-out tools, and it still could not
see into the implementation stage.

## What a turn costs

One landing at a time holds the turn, so the turn's seconds are the scarce resource. The
green batches of 2026-11-26 and 2026-11-27 whose logs are clean show where they go.

- **A turn takes about 220 to 250 s for each PR it merges.** Twenty PRs merged in 4380 s of
  turn on 2026-11-27, and 29 in 7170 s the day before.
- **The batch's CI run is two thirds of the turn**, with a median of 360 s.
- **The rest is polling.** The holder's own merge follows the green run by a median of 45 to
  60 s, and each member's by 30 s. Both are whole polls of 30 s. A turn that merged four PRs
  took 510 s, and about 150 s of it was the gap between a check finishing and the next poll.
- **A batch merged 2.5 PRs on average**, against a limit of 4.

The log lines that mark a turn's steps open with their UTC time: the take, a branch update,
a batch's run starting and its verdict, the split's answer, and the turn given back or up
(`outcome.say`'s `at`). The seconds a red run or a conflict cost a turn are their
difference. Before 2026-12-04 the lines had no time, so the costs
[#11354](https://github.com/DanielH2018/server/issues/11354) counts are upper bounds.

### Queue wait

The operator ruled on 2026-12-04 that the landing turn is held to queue wait. The ruling
restates the bar of [#9667](https://github.com/DanielH2018/server/issues/9667), and D9 does
not change.

- **Turn wait counts a member's own CI run.** Under D9 a draft's one CI run happens inside
  a turn. A landing that another landing's batch merges waits in `turn._wait` until that
  merge, so the ledger's `turn_wait` holds the holder's batch run, which is the member's
  own run. On 2026-12-03 from 12:30 UTC, the 51 landings merged by another landing's batch
  read a turn-wait p90 of 1470 s, against 630 s for the 60 that held a turn of their own.
- **Queue wait is turn wait less that run.** For a landing that another landing's batch
  merged, the ledger's `batched` field holds the seconds from the start of the batch run
  that tested its head to its merge. The holder writes them beside `merged` in the
  member's place in the line (`line.Answer`), counted from when it opened the batch's pull
  request, so a run kept from the `next` grant counts from before the holder's turn. Queue
  wait is `turn_wait` less `batched`. For a landing with a turn of its own, `batched` is
  empty and queue wait equals turn wait.
- **The bar.** On a day with 100 or more landing attempts, the merged landings' queue wait,
  summed, is under half of their `wait_merge`, summed. The p90 of their queue wait is under
  600 s.
- **The ledger is the source, not the detach logs.** The ledger's `wait_merge` carries a
  fresh-checkout parent's time over (`fresh.LEDGER_ENV`). A detach log's `merged after`
  restarts at zero in the fresh checkout's landing.

To read a day against the bar, run
`uv run python scripts/diagnostics/probe.py queue-wait --day YYYY-MM-DD`. It exits 0 when the
day meets the bar, 1 when it misses it, and 3 for a day with fewer than 100 attempts. A line
logged before the ledger carried `batched` reads its queue wait as its whole turn wait.

### The holder polls every 10 s

A landing that holds the turn sleeps `options.TURN_POLL_S` (10 s) between polls, and a
landing that waits for it sleeps `LAND_MERGE_POLL` (30 s by default). The holder's polls
cover the wait on the batch's run (`batch_github.await_run`), the wait on its own PR's run, and
each member's merge. `landing_machine._timeout_or_sleep` picks the interval from
`LandingState.in_turn`. `Options.turn_poll` caps the holder's interval at `LAND_MERGE_POLL`,
so holding the turn never slows a landing. A rate-limited read still waits out the quota for
at least `LAND_MERGE_POLL`.

One landing holds the turn at a time, so only one landing spends this rate. The calls one
poll makes in the turn, counted through the merge wait's fakes, are below. A head with up to
100 check-runs reads them in one page. A PR head and a master commit read on 2026-11-28 had
42 and 47.

- **The wait on the batch's run** reads the tip's check-runs: 1 core REST call a poll, or
  360 an hour.
- **A pending head** reads the PR (`pulls/<n>`) and its check-runs: 2 core calls a poll, or
  720 an hour, against 240 at 30 s. That is 14% of the 5,000-call core quota.
- **A green head whose merge GitHub refuses** reads the PR, its check-runs, the compare
  against master and the merge `PUT`. An aggregate refusal adds the branch rules and the
  check-runs again. That is up to 6 core calls and 1 GraphQL call (the commits) a poll, or
  2,160 core calls an hour. That loop lasts while GitHub's checks lag the green read, which
  took a median of one 30 s poll. A member's wait ends at `batch_members.MEMBER_TIMEOUT_S`, so one
  member spends at most 360 such calls. The holder's own merge wait runs to `merge_timeout`
  instead, unless a check GitHub never finishes ends it after `stuck_checks.AFTER_S`.
- **The merge `PUT`s of that loop** are 6 a minute and 360 an hour, against 120 an hour at
  30 s. GitHub's secondary limits allow 80 content-creating requests a minute and 500 an
  hour, shared with every other write the identity makes (`docs/deploy/ci/github-quota.md`).

### The run waits on one job, not on runners

Two batch runs, read job by job from GitHub:

- Run 46054678957, with no host change, took 358 s. The `hooks` job ran 335 s, and its full
  sweep step 283 s. The next job to finish was a `pytest` shard at 243 s.
- Run 46065308899, with a host change, took 555 s. `host_packages (26.04, 3.14)` ran 417 s,
  and its updater cases 375 s. It starts 114 s in, after the build job. The next job
  finished at 240 s.
- No job in either run waited more than 22 s for a runner. In the 16:50 to 18:00 burst a
  median of 4.5 hosted jobs ran against the cap of 20.

So the run lasts as long as its slowest job, and the runners beside that job sit idle.

### What a local runner would change

Nothing that helps. `docs/deploy/ci/ci-throughput.md`, *Phase C, not planned*, measured runner pods on
2026-11-20, and the operator ruled against them. Its three findings still hold, and the
figures above agree with them:

- **A pod is slower than a hosted leg.** A hosted `hooks` or `pytest` job ran 145 s at the
  median, each on a machine of its own. One pod on daniel-box ran the suite in 209 s on 8
  workers. A full hook sweep on daniel-box, timed for this page on 16 cores, took 201 s of
  wall time and 554 s of CPU, against 166 s and 283 s for that step in the two hosted runs.
- **The run does not wait for a runner.** A pod wins only when the hosted wait is over about
  100 s, and the batch runs above waited 22 s at most.
- **The hosts are loaded when landings burst**, and both fell below the 8 GiB memory floor in
  the fortnight measured.

The question reopens on one measurement: two full runs at once would need up to 30 hosted
jobs against the cap of 20 (`docs/archive/landing-speed.md`, *A run's jobs in flight*). Slice 7
therefore starts a run under the `next` grant only while the jobs in flight leave room for
one run's peak, so pipelining adds no demand past the cap. Replayed without that rule,
2026-11-28 from 14:52 to 21:00 UTC peaks at 41 jobs.

Local work does help in one place, before the queue. A draft's first CI verdict comes at its
turn, and eleven landings ended `pr-ci-red` on 2026-11-27. A pre-flight on the session's own
host ([#10521](https://github.com/DanielH2018/server/issues/10521)) names a red PR before it
costs a turn. Its result is advisory, by ADR-0032.

### What would use the turn better, in order

1. **Fill the batch.** Tickets and the fix for #10559 put every waiting draft where a holder
   can stack it, and [#10527](https://github.com/DanielH2018/server/pull/10527) raises the
   limit to 6. The same run then carries more PRs.
1. **Poll faster while holding the turn**
   ([#10574](https://github.com/DanielH2018/server/issues/10574)). Only the holder polls at
   the faster rate, so the quota cost is one landing's.
1. **Split the run's slowest job**
   ([#10575](https://github.com/DanielH2018/server/issues/10575)): the `hooks` sweep and the
   host-package updater cases, onto hosted runners that sit idle. `docs/deploy/ci/ci-throughput.md`,
   *The `hooks` and `host_packages` jobs run two legs each*, has the split. A run with a host
   change stays near 400 s, because the build job and `upgrade_path` run in series
   ([#10591](https://github.com/DanielH2018/server/issues/10591)).
1. **Stop spending turns on landings that cannot merge.** The pre-flight, and the `next=`
   field that tells a session what a failed landing needs.
1. **Overlap the next batch's run with this batch's run and merges** (slice 7, built), and
   let a batch run its CI while a serial landing deploys.

## Options still open

`docs/archive/landing-speed.md` is the measurement record behind this page. Its open options
live here. Each is ranked by the turn time it frees against the complexity it adds.

1. **Run a draft's affected tests on daniel-box while its landing waits for the turn**
   ([#11256](https://github.com/DanielH2018/server/issues/11256)). A `prek`-only check on
   drafts would have caught none of the 2026-11-27 red landings, because every red was a
   `pytest` leg or `renovate config validator`. CI's own test selection held each of the
   seven own-head reds, and four of those landings waited 990 s or more for the turn. A host
   run costs no runner slot. Its false-red rate is unmeasured, so the first build logs its
   verdict beside the hosted one, and runs at most about 2 at once (ADR-0032). The other
   route, the two guards `repo_guards.LISTED` now holds
   ([#10609](https://github.com/DanielH2018/server/issues/10609)), is built.
1. **Shorten the soak's window W further.** W is 52% of a `settled` deploy's median 962 s.
   The operator ruled on 2026-12-03 that `AlertmanagerNotificationsRateLimited` carries
   `soak: "false"`, which takes W for an `observability`-only change from 1020 s to 240 s
   ([#10603](https://github.com/DanielH2018/server/issues/10603)). A deploy runs after the
   merge, so a shorter soak frees turn time only inside a serial PR's drain, and it weakens a
   safety check. It ranks last, and it waits for a new measurement.
1. **Narrow which `k8s/services.yml` edits are serial.** The operator ruled on 2026-11-19
   that every edit is serial (`live_limit.py`, `DECIDED:`). Nothing measured since reopens
   that ruling.

## The deploy UI reads the machine's state

`hosts/components/deploy-ui/` is the one browser view of landings in progress, by the
operator's ruling of 2026-11-06. `probe.py landing` reads its API. The page reads each
landing's state record, described below, and the turn, serial and slot locks. It shows the
landings of both hosts in queue order, each with its state, its time in that state and its
progress. Its log viewer still groups a log's lines by their `== N/M` step headers, but no
state comes from a log sentence. `hosts/components/deploy-ui/CLAUDE.md`, *Landing queue*, has
the rules.

### One state record for each live landing

The transition writer of slice 1, `land_lib/transitions.py`, has two outputs.
`land_lib/core/landing_state.py:State` is the one enum of state names.

- **A state record on the turn host**, `/run/lock/homelab-land-line/<pr>.<uid>.state`, one
  JSON object written by an atomic rename. It holds `pr`, `host`, `pid`, `state`, `since` (when
  the landing entered the state, in epoch seconds), `history` (the states before it with
  their `since`), `progress` (`done`, `total` and `what`, or null), `verdict`, `reason`,
  what a landing in `yielded` waits for, and `cause`, `tags` and `next`. A landing
  on daniel-server writes it through ssh, as it writes its place in the line. The record
  stays after the verdict and names it, so a record whose pid is gone and whose state is not
  `verdict` is a landing that died. The record in `verdict` also names the verdict's cause,
  the landing's deploy tags as a list, and its `next` action, the same token its
  `LAND-RESULT:` line prints. A landing that raised before it named a verdict records
  `aborted` and no next action. A record before the verdict holds "", an empty list and "" in
  those three. `land.sh --status` carries all three on each `ended` row, so the deploy UI
  can name a daniel-server landing's next action without its log. Its `promotion_causes`
  list names the causes whose landing's one open action is promoting a merge commit master CI
  passed, `promote-held` and `promote-timeout` (`outcome.PROMOTION_CAUSES`). A later
  promotion that covers that commit finishes such a landing. `ci-red` is not listed, because
  its merge commit never went green. Each `next` action carries `promotion`, true for
  `wait:landing-clear` alone: that landing waits only on master CI or the hold, so a later
  promotion of a green commit pushed after its merge deploys its merge commit. Its
  `soak_causes` list names `soak-failed` (`outcome.SOAK_CAUSES`): a later soak that passes
  on a commit pushed after the merge moves `last-good` past it and settles such a landing. Each `ended`
  row's `merged_at` is the epoch second the landing first entered a state after the merge,
  or null when it never did. The
  `regraded_by` map names each verdict that a later landing of the same tags settles, to the
  verdict that landing ends with: `unhealthy` to `settled` (`outcome.REGRADED_BY`). The
  deploy UI's *Needs attention* rule matches a row against these three and copies no cause,
  verdict or `next` token (`hosts/components/deploy-ui/CLAUDE.md`, *Needs attention*). The
  uid in the name is the writer's: the directory is
  sticky, so no user can replace a record another user left, and a PR landed by both
  `ubuntu` and `claude` has one record from each. The reader takes the newest `since`.
  The writer sets mode 0644, whatever its `umask`, so the deploy UI's user reads every
  user's record.
- **Removing old records is the writer's job**, because the sticky directory lets only the
  writing user remove its own. Each write of a record removes that user's records last
  written more than `line.RECORD_KEPT_S`, a day, ago. The reader shows no record older than
  the same constant.
- **A transition record in syslog**, one logfmt line under the `landing-annotation` tag:
  `event=land_transition pr from to at verdict`, and `kind` on a line into `queued`. Loki
  keeps it, and `pipeline_timeline.py`
  can read it. The event is not named `landing...`, because every Landings board query
  selects `|= "event=landing"`.
- **A release record in syslog** under the same tag,
  `event=land_serial_released pr at`, once a landing that held the serial lock gives it up
  after its verdict (`slots.give_up_serial`). `land_replay.py` reads it to end a serial
  landing's span past its merge.

Progress comes from reads the landing already makes: check-runs finished of check-runs
listed from each CI read (`await_ci.wait`'s `on_runs`), Kustomizations settled of those
waited on from each `land_wait` poll (`on_ready`), hosts applied of hosts from the host wait,
and members merged of members from a batch's merges.

The page reads the state records. A record is a file on the page's own host, so the page
does not depend on Loki to show a landing that is deploying Loki.

### What the page shows

- **The queue, in order:** the landing that holds the turn, then each waiting landing in the
  order the turn serves them, with its position. A landing that stepped out shows what it
  waits for.
- **The pipeline's stages:** one lane each for before the turn, in the turn, after the merge
  and ended, with a card per landing in its state's row. The landing in Ahead shows beside
  the holder whose run it is stacked on, and the holder's batch members show as one group.
  Gauges show the turn, the `next` grant, the serial lock and the slots.
- **Each landing's state,** with the time in it and the states behind it.
- **Progress within the state.** Each comes from a read the landing already makes, so it
  adds no GitHub call:
    - Queued: the tickets ahead.
    - Testing, Proving and MasterCI: checks finished of checks expected.
    - Merging a batch: members merged of members.
    - Yielded: the serial landing it waits for, or the seconds to the quota's reset. The
      state record's `reason` carries it, not `progress`, because it counts nothing.
    - Promoting: Kustomizations ready of total, then the soak's status.
    - HostWait: hosts applied of hosts.
    - Grading: tags gated of tags.
- **The change around the landing**
  ([#10577](https://github.com/DanielH2018/server/issues/10577)): one row for each open
  change, with its stage and its state within the stage, each read from the tool that owns
  the stage. This is the live half of the read model, and `pipeline_timeline.py` is the
  half that looks back. `hosts/components/deploy-ui/CLAUDE.md`, *Changes*, has the rules. The
  stages are implementation, review, waiting to land, landing, deploying and ended, and a
  landing's record splits at the merge: `merged` and the states after it are deploying.

### How the page stays current

- The state names are one enum in `land_lib`, and a test fails when a state has no label on
  the page. The verdict names are already held to `outcome.VERDICTS` this way.
- The page renders a state it does not know by its raw name, so a landing on newer code is
  never blank.
- The phase stops coming from log sentences, and that derivation is deleted.
- `hosts/components/deploy-ui/CLAUDE.md` changes in the PR that changes the page.
- **HISTORY —** until 2026-12-03 the deploy UI's *Open pull requests* table carried a `land`
  button, which ran `land.sh --pr <n> --since <sha>` detached. That form follows a PR someone
  already merged, so it could not land an open one, and the operator ruled to remove it.

## The plan, in slices

Each slice lands on its own through `land.sh`, keeps every check, and leaves something to
exercise. Order is middle-out: the contract and the model first, then the code behind them.

1. **State and transition records**
   ([#10561](https://github.com/DanielH2018/server/issues/10561)). `Ledger` holds a landing's
   stamps and writes them once, at the end. This slice writes a state record on the turn
   host and a transition record in syslog at each state change. A landing that hangs or dies
   then leaves its history, and the deploy UI and `pipeline_timeline.py` can read it. No
   behaviour change.
1. **The turn's ordering decisions as pure functions**
   ([#10562](https://github.com/DanielH2018/server/issues/10562)), built. `may_take` and
   `stackable` move into `core/`, with the rules the code follows at master, and `turn._wait` and
   `batch_members.choose` call them. The prototype's state machine checks the functions the code
   calls. No behaviour change.
1. **Tickets** ([#10564](https://github.com/DanielH2018/server/issues/10564)), built. The fix
   for #10559 landed first: a draft that steps out keeps its place. Then the ticket in each
   place, deferral to an older fresh ticket, and stacking in ticket order. This is the first
   behaviour change. The operator gave the go-ahead on 2026-11-28.
1. **The landing machine for the pre-merge half, by direct cutover**
   ([#10570](https://github.com/DanielH2018/server/issues/10570)), built.
    1. `LandingState`, `step` and the characterization traces land first. Nothing calls
       `step`, and the tests hold it to the traces.
    1. One PR replaces the loop in `merge.await_merge` with the driver and deletes the loop.
       The differential test and the traces guard it.
1. **The queue machine owns scheduling**
   ([#10571](https://github.com/DanielH2018/server/issues/10571)), built. Batch formation,
   the serial rule and the rules that bar a merge move from `turn`, `batch` and `slots` into
   `schedule`. #10284 becomes a ruling and a one-line change. One read changes: a rule reads
   the no-promotion window and the slots once for each decision. Before this slice a
   stacked k8s draft read the window twice, and a serial PR inside the window read the
   slots twice.
1. **Replay simulator** ([#10576](https://github.com/DanielH2018/server/issues/10576)), built.
   It compares batch size, tickets against the race, pushed grants, pipelining and
   serial-last on a recorded window, and reports the peak of concurrent CI jobs. A record
   written before the line into `queued` named the PR's kind reads every landing as
   `Kind.OTHER`, so on such a window serial-last replays as tickets do
   ([#10734](https://github.com/DanielH2018/server/issues/10734)). Tickets merged at 14:52 UTC
   on 2026-11-28, so that day replays as two windows:
    - Before 14:52 the race ran, and `race-6` replays 1710 s of turn wait against the
      ledger's 1620 s, over 20 landings.
    - From 14:52 to 21:00 tickets ran, and `tickets-6` replays 12270 s against the ledger's
      11580 s, over 35 landings. Both are within the tool's 10% tolerance. That day's
      ledger held no wait for a landing that handed its turn over, so the transition
      records' total for the window is 13830 s. Since
      [#10735](https://github.com/DanielH2018/server/issues/10735) the fresh checkout's
      landing starts its `turn_wait` at its parent's (`fresh.LEDGER_ENV`), and since
      [#10861](https://github.com/DanielH2018/server/issues/10861) the replay pairs that
      line with the landing that handed off.
    - In that window, batches of 4 replay as batches of 6 do, because almost no holder
      stacked a draft that day.
    - The median time from a first ask to a merge is 541 s under `tickets-6`, and pushed
      grants cut it to 431 s. The ninetieth percentile stays between 1893 s and 2039 s under
      every policy.
    - The merges an hour do not move under any policy. The day's arrivals set them, not the
      turn.

   The window from 2026-12-02 23:40 to 2026-12-03 23:59 UTC reproduces within 10%. The
   capped `next` grant ran, and `pipelined-capped-6` replays 109470 s against the ledger's
   113370 s over 200 landings. `tickets-6` replays 161730 s.
    - The replay counts every workflow's Actions run against the job cap, as
      `next_grant.jobs_in_flight` does. That day GitHub started about 150 runs an hour,
      and each run younger than `queue_machine.RUN_FANOUT_S` counts as a peak. Counted
      so, the replay grants `next` in 29 of 164 takes, against 63 of 177 when it counted
      the landings' runs alone. When
      [#11292](https://github.com/DanielH2018/server/issues/11292) counted them, 19 of
      the 46 PRs a holder merged fell to the holder the record names, against 12.
    - The replay serves the 54 landings that started in the six hours before the window.
      Without them, the landings that started from 23:40 to 01:00 replay 7140 s of turn
      wait under `pipelined-capped-6` against the ledger's 21390 s, because a serial
      landing that started before 23:40 bars nothing. With them they replay 15360 s
      ([#11329](https://github.com/DanielH2018/server/issues/11329)).
    - A policy that did not run carries into the window the backlog it builds over those
      six hours. That is why `tickets-6` replays 161730 s here, against 112680 s with no
      landing before the window.
1. **Pipelining** ([#10578](https://github.com/DanielH2018/server/issues/10578)), built on
   the operator's go-ahead of 2026-11-28. *The `next` grant* above has the design. The
   figures come from the replay of 2026-12-10 UTC, the first full day with `tip=` on every
   line into `testing`, with each run's jobs counted by `jobs.RUN_JOBS`. The capped `next`
   grant ran that day, and `pipelined-capped-6` replays 184080 s of turn wait against the
   ledger's 182040 s over 93 landings, within the tool's 10% tolerance.
    - With the job cap applied (`pipelined-capped-6`), 4 of 85 takes started their run
      before the turn. Pipelining gains nothing on this day. The mean time from a first ask
      to a merge rises from 2383 s under `tickets-6` to 2407 s, and the median from 814 s
      to 1022 s. The turn wait rises from 193200 s to 194880 s. The peak rises from 28
      jobs to 30. The replay counts the jobs with `queue_machine.run_jobs`, as the landing
      does, so a grant waits about 220 s into a run with a host change.
    - The cap counts every workflow's Actions runs. Replayed without the runs of other
      workflows, 5 of 85 takes start early.
    - With no cap (`pipelined-6`), 11 of 86 takes start early. The mean falls to 2360 s
      and the turn wait to 186780 s, the median rises to 917 s, and the peak rises to 32
      jobs.
    - A landing waiting out a bar out of the turn rejoins on the poll grid of the time its
      record shows it asked again
      ([#12313](https://github.com/DanielH2018/server/issues/12313)). Before it did, this
      day replayed 164730 s under `pipelined-capped-6`, and pipelining read as a gain of
      9360 s of turn wait. At 13:50 UTC the k8s 11745 rejoined 6 s ahead of the serial
      11746, which the record shows rejoining first. That held 11746's serial span 12
      minutes past its recorded end, and the six landings the record shows waiting behind
      11751 from 14:25 took the turn ahead of it.
    - The day was congested. 9 of the 93 ledger lines read a turn wait of 5520 s or more,
      and six landings went on without the turn when their wait reached `merge_timeout`.
      The replay ends a wait at `merge_timeout` as `turn._wait` does, and reads a landing
      that went on without the turn as merged when it merged after
      ([#12177](https://github.com/DanielH2018/server/issues/12177)). Before it did, it
      replayed 246780 s for this day under `pipelined-capped-6`, because a wait ran on
      past the timeout and each of the six landings read as a draft that never merged,
      which turned every batch that stacked one red.
    - Since [#10839](https://github.com/DanielH2018/server/issues/10839) the line into
      `testing` says whether the holder published a tip (`tip=true|false`). In a replay of
      a window written since then, a holder that stacks no draft publishes none where the
      record shows none. The code publishes none for a holder whose branch update failed
      or did not show in time, or whose head is behind master with no path moved. The
      count of `tip=false` lines gives the share of holders that published none. On both
      hosts, the lines into `testing` that read `tip=false` were 11 of 63 on 2026-12-10
      (17.5%), 2 of 89 on 2026-12-11 and 2 of 44 on 2026-12-12: 15 of 196 over the three
      days (7.7%). From 2026-12-09 22:52 to 2026-12-10 13:50 UTC, 7 of the 40 lines read
      `tip=false`, and five of those seven landings ended `merge-conflict` within 20 s,
      because their branch update failed.
1. **Post-merge phases as states**
   ([#10572](https://github.com/DanielH2018/server/issues/10572)), built. Resolving, master
   CI, promotion, hosts and health are states of the machine. Slice 1 wrote their transition
   records, and this slice adds the verdict map. No behaviour change.

Eight more slices stand beside those eight. None waits for the landing machine.

- **The stage contracts:**
    - `LAND-RESULT:` names the next action
      ([#10565](https://github.com/DanielH2018/server/issues/10565)).
    - The pre-flight result ([#10521](https://github.com/DanielH2018/server/issues/10521)).
    - The launch gate reads the queue's depth
      ([#10566](https://github.com/DanielH2018/server/issues/10566)).
    - The timeline counts the landings for each PR
      ([#10568](https://github.com/DanielH2018/server/issues/10568)).
- **The turn's time:**
    - The holder polls faster ([#10574](https://github.com/DanielH2018/server/issues/10574)).
    - The run's slowest job is split
      ([#10575](https://github.com/DanielH2018/server/issues/10575)).
- **The deploy UI:**
    - The landing view, after slice 1
      ([#10573](https://github.com/DanielH2018/server/issues/10573)).
    - The change view, after it
      ([#10577](https://github.com/DanielH2018/server/issues/10577)).

Two defects found during the validation are filed apart from the slices:
[#10559](https://github.com/DanielH2018/server/issues/10559), the lost place, and
[#10560](https://github.com/DanielH2018/server/issues/10560), a lock that outlives
daniel-server.

## Costs and risks

- **This is the code every session lands through.** A bug in a slice stalls every landing.
  The cutover in slice 4 is the largest single change. The fresh-checkout re-run still
  protects landings that started on older code, and a revert of one PR restores the loop.
- **A model in the test tree can drift from the code.** The prototype is such a model, and a
  review of its tests marked nine of ten as discards for that reason. Slice 2 therefore
  lands the functions with the code calling them, so no second implementation exists.
- **Complexity delta.** The target moves logic rather than adding it. The pre-merge modules
  hold about 2,850 lines. The core plus the slimmer modules should hold about the same, with
  the decisions in pure functions and the I/O behind `Tools`. Tickets add one field to a
  place and one check before the lock. The test suite shifts from call-order assertions to
  invariant and table tests, and the call-order tests that only pin a sequence retire as each
  slice lands.
- **Rulings that stay.** D9 (drafts run no CI), D10, the serial ruling of 2026-11-19, the
  slot count, `DRAIN_S`, ADR-0032's runner pods, and every `DECIDED:` marker under
  `land_lib/`. Each becomes a named constant or invariant in the core, with its marker moved
  beside it.
