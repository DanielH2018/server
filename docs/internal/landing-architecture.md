# How Landing Is Built

`land.sh` merges a pull request and follows it to a verified deploy. This page says how the code
behind it is put together: the states a landing moves through, the queue that landings share, the
rules that must always hold, and how the tests check them.
[Landing a Pull Request](../deploy/landing/landing.md) says how to run it and what each verdict means.
*What a batch run proves* below says what one CI run on a batch covers.

The code is `scripts/deploy_tools/land_lib/`. It keeps decisions apart from actions:

```text
land_lib/
  core/                  decides: no I/O, no clock, no sleep
    landing_state.py     every state, and LandingState, the one record of the merge wait
    landing_machine.py   step: the state and one answer in, the next state and actions out
    landing_actions.py   the actions step can ask for, and the answers it can get
    queue_state.py       the queue as one landing has read it
    queue_machine.py     schedule: who takes the turn, which drafts to stack, when to merge
    invariants.py        the queue's rules, as checks over plain values
  merge.py               the driver: carries out each action step returns
  every other module     its own reads and writes, through Tools
```

`merge.await_merge` holds no decision. It performs what `step` returns, and hands back what it read.
Every call to GitHub, git, a lock or the cluster goes through `Tools`, which the tests replace with
a fake. `test_land_imports.py` refuses a module in `core/` that imports anything but its siblings
and a short list of standard modules.

Three parts still decide outside `core/`: the turn's polling and handover (`turn.py`), the stacking
of a batch (`batch_stack.py`) and the merging of a batch (`batch.py`).

## The landing state machine

```text
Armed ─► OwnRun ─► Queued ◄────────┐
  │        │         │  ▲          │
  │        │         │  └ Yielded ◄┤   (rate limit)
  │        │         ▼     │       │
  │        │      Holding ─► Testing ─► Proving ─► Merging ─► Merged
  │        │         │          │                     │          │
  │        │         │          └ Split               └ Rejoining┘ (master moved)
  │        │         └─► NoTurn ──────────────────────► Merging
  │        ▼
  └─► HandedOff          Merged ─► Resolving ─► MasterCI ─► Promoting ─► HostWait ─► Grading
```

Before the merge:

- **Armed.** The landing locks its PR and checks that it may land it: the PR is open, its author
  and its paths are allowed, and its body closes no issue by accident.
- **HandedOff.** The landing goes on elsewhere: as master's landing code after it renewed itself, or
  in a lander unit. The verdict is that landing's.
- **OwnRun.** A PR that was opened ready has a CI run of its own. The landing waits for it without
  the turn. A draft skips this state.
- **Queued.** The landing waits for the turn. A draft with no CI run stands in the line, where the
  holder of the turn can stack it.
- **Holding.** The landing has the turn, and forms a batch from the drafts in the line.
- **Yielded.** The landing gave the turn back for a rate-limit wait. It asks again afterwards.
- **Testing.** One CI run covers a tree stacked on a known commit of master: the batch's run, or
  the PR's own.
- **Split.** The batch was not green. The holder's own run decides whether the other PRs go back to
  the line or land alone.
- **Proving.** After a green batch, each PR is labelled and marked ready. Its own run skips its
  jobs but still has to report the required checks.
- **Merging.** The landing reads the hold, the no-promotion window and the stale-base rule, then
  merges the exact commit that was tested.
- **Rejoining.** Master moved. The PR becomes a draft again, its branch is updated, and it stands in
  the line.
- **NoTurn.** The wait for the turn timed out, or its lock file could not be opened. The landing
  goes on without the turn, and merges under the stale-base rule alone.

After the merge, **Resolving** works out what the change deploys, **MasterCI** waits for master's
run, **Promoting** waits for Flux and the soak, **HostWait** waits for the hosts, and **Grading**
runs the health gate.

`verdict_map.ENDS` lists the verdicts each state may end with. A landing that ends with one its
state does not list keeps its verdict and prints a warning, which the test suite treats as a failure.
Every landing ends with exactly one verdict: `outcome.Outcome` gives an exit-1 end that names none
`refused`, and raises on an exit-75 end that names none (`test_land_outcome.py`).

## The queue

The turn is one lock file on daniel-box, and every landing runs there. `land.sh` on another host
starts the landing on daniel-box over ssh and copies its log back (`land_lib/remote.py`), so no lock
is held over ssh. The landing that holds the turn is the only one between its CI
run and its merge. Each landing runs `schedule` over what it reads of the queue, so no daemon
coordinates them, and the lock is the only thing that keeps two landings apart.

- **Each waiting landing holds a ticket**, the time on daniel-box when it first asked. It tries the
  lock only when no live ticket ranks before its own.
- **A holder stacks the oldest drafts**, up to `MAX_STACKED` PRs with its own.
- **A single PR goes ahead of a fan-out's or a milestone's.** Those stand in the bulk lane
  (`lane.py`), and rank as if they had asked `BULK_BEHIND_NS`, one hour, later. A single PR's
  landing stacks no bulk draft.
- **A landing that gives the turn back keeps its ticket**, so it keeps its order.
- **A PR that changes a forward-only pin's role joins no batch.**

`schedule` asks for each fact when a rule needs it, so a landing reads nothing extra. A read that
fails bars nothing (`live_limit.fail_open`).

What happens when something dies:

- **A waiting landing dies.** Its ticket goes stale after `FRESH_S`, 120 s. Younger landings wait
  for it until then.
- **The holder dies.** The kernel frees its lock at once.
- **daniel-server loses power or its network after it asked for a landing.** The landing on
  daniel-box goes on to its verdict. Only the copy of its log on daniel-server stops.
- **daniel-box is off.** daniel-server lands the PR itself, with lock files of its own and without
  the turn.

## What a batch run proves

The holder stacks each member's head on a `queue/<its PR>` branch with GitHub's `merges`
endpoint (`batch_stack.py`), and one CI run tests the top of the stack.

- **A member's own run takes two short jobs.** `prove` runs on a PR with the `landing-batch`
  label and asks whether the head carries a tested-tree record (`tested_tree.py prove-head`). The
  holder labels every member together, at the heads the batch stacked, once its own PR has merged
  and while master is that merge commit, so their short jobs run side by side. Each member still
  merges only while master is the commit it was stacked on (`stale_base.batch_tested`). A PR that
  was labelled and then did not merge goes to draft and back with no label, which starts a full
  run. The operator ruled on 2026-12-31 that the members are labelled together: a holder killed
  between the labels and the merges leaves members ready on a run that tested them only behind
  each other, and master's own run tests what lands.
- **The other required checks run once, on the top of the stack.** `flux-deletion-drill` and
  `renovate config validator` pass on a member when they were green there
  (`.github/actions/batch-check`). A red, skipped or missing one runs in full.
- **The batch's gate records each member's tree.** The `pr_gates` job rebuilds each stacked tree
  from the run's base and the members' heads, and records nothing unless the last one is the tree
  the run tested (`tested_tree.py stack-batch`). It takes PR numbers only, because anyone who can
  open a PR can name a head and a tree of their choosing.
- **Only the last stacked tree is tested**, so an earlier commit of a batch can be red by itself.
  The operator accepted this on 2026-11-13.
- **Only a landing that can already merge to master can push a `queue/` branch.** The `agent
  branch fence` ruleset lets only the admin role and Renovate create a branch outside
  `worktree-claude+**`. A fork's head is never stacked. `stack-batch` refuses one, but that
  refusal is not the boundary, because a PR run takes its scripts from the merge it tests.
- **A holder stacks only heads it was allowed to land**, from landings of its own user, after its
  own checks on each, the landing policy included.
- **The batch's own PR is never merged.** A rebase merge leaves the members' PRs closed and
  unmerged, and a merge commit puts every commit of every branch on master. A squash merge of
  each member keeps one commit a PR.
- **The middle commits of a batch can get no bundle**, because a newer pending `images` job
  evicts an older one. `decide` then promotes the newest commit that has one.

## Rules that must always hold

- **A merge makes a tree that a green run tested**, or master's own run tests it. The merge names
  the tested commit, and `stale_base.py` refuses a PR whose files master changed since.
- **One landing holds the turn.** The lock holds this. A landing in NoTurn is outside it by design:
  the turn saves CI runs, and is not a safety gate.
- **No landing is overtaken** by one that asked later in the same lane
  (`invariants.no_overtaking`), and a free turn does not stay free while a landing could take it
  (`invariants.free_turn_is_taken`).
- **Inside the weekly no-promotion window, k8s PRs merge one at a time**
  (`invariants.window_merges_one_at_a_time`). A failed read of the window or the slots lifts this.
- **A PR in a kind that lands alone shares no batch** (`invariants.lands_alone`).
- **A green run is not thrown away.** While master has not moved, a tested head merges and never
  goes back to the line.
- **A holder does not wait for something only a person can change.** No single check holds this.
  Four limits approximate it: `stall.step`, `stuck_checks`, `failing_checks` and
  `batch_github.RUN_TIMEOUT_S`.

## How it is tested

Hypothesis drives the queue, the slots and the stall rule through random orders of events, and
checks the rules after each step (`test_land_queue_machine.py`, `test_land_slots_properties.py`,
`test_land_stall_properties.py`). A coverage test beside the queue's machine fails when the random
queues stop reaching an event.

`test_land_merge_wait_machine.py` runs one random scenario through the real driver over faked calls
and through `step` alone, and asserts the same actions from both. It fails on a driver that skips,
adds or reorders an action. Both sides run `step`, so it does not report a changed decision.

## The record each landing keeps

`transitions.py` writes two records at each change of state. Its docstring lists every field.

- **A state record** on daniel-box, `/run/lock/homelab-land-line/<pr>.<uid>.state`. It holds the
  state, the states before it, the progress, and at the end the verdict and the next step. A record
  whose process is gone and whose state is not `verdict` is a landing that died.
  [The Deploy Page](../deploy/landing/deploy-page.md) shows these records.
- **A line in syslog**, `event=land_transition`, which Loki keeps.

A failed write never fails a landing.

## What a turn costs

One landing at a time holds the turn, so its seconds are the scarce resource. Most of a turn is the
batch's CI run, and the run lasts as long as its slowest job.

### Queue wait

The operator ruled on 2026-12-04 that the turn is held to queue wait, not turn wait. A batch
member's own CI run happens inside another landing's turn, so its turn wait counts that run. Queue
wait is `turn_wait` less `batched`, both fields of the landing's annotation. For a landing with a
turn of its own the two are equal.

The bar, on a day with 100 or more landing attempts: the merged landings' queue wait, summed, is
under half of their `wait_merge`, summed, and nine in ten of them wait under
600 s in the queue. To read a day against it, run this command:

```bash
uv run python scripts/diagnostics/probe.py queue-wait --day YYYY-MM-DD
```

It exits 0 when the day meets the bar, 1 when it misses it, and 3 for a day with fewer than 100
attempts.

### The holder and the line poll every 10 s

A landing that holds the turn sleeps `options.TURN_POLL_S`, 10 s, between polls, and so does a
landing that stands in line for it. A landing that waits for anything else, such as a merge made
elsewhere or a landing slot, sleeps `LAND_MERGE_POLL`, 30 s by default.

A landing in the line reads a lock and the line's files on daniel-box, so its polls cost no
GitHub call.

Only one landing holds the turn, so only one spends GitHub calls at the faster rate:

- Waiting for the batch's run takes 1 call a poll, 360 an hour.
- Waiting for a PR's own run takes 2 calls a poll, 720 an hour, of the 5,000 GitHub allows.
- A green head whose merge GitHub refuses takes up to 6 calls a poll. The refusal usually clears in
  one poll. A batch member's wait ends after `batch_members.MEMBER_TIMEOUT_S`.

A rate-limited read waits for the quota, for at least `LAND_MERGE_POLL`.

## Why it works this way

- **No daemon owns the queue** (ruled 2026-11-27). A daemon would run one version of the landing
  code and need a restart at each change, and a landing would still need a path for when it does not
  answer. It would save each landing the wait for the next poll.
- **The parts of a change's life share values, not one machine** (ruled 2026-11-27). A landing tells
  the next tool what to do through `next=` on its `LAND-RESULT:` line. One machine from issue to
  close would need a store of its own, and still could not see inside a Claude session.
- **Tickets replaced a race.** On 2026-11-27 a landing that gave the turn back left the line, and
  twelve later landings passed it in 92 minutes.
- **CI runs on GitHub's runners only.** A pod on daniel-box ran the suite slower than a hosted job,
  and a batch's run does not wait for a runner ([No Self-Hosted CI
  Runner](../adr/0054-ci-gets-no-self-hosted-runner.md)).

[The plan this was built from](../archive/landing-architecture-plan.md) holds the measurements,
the options compared and each step's issue.

### Tried and removed: a waiting draft's tests on daniel-box

Do not rebuild this without a new reason to expect a different result. From 2026-12-04 to
2026-12-24, a landing that waited in line on daniel-box ran its draft's affected tests there, to
name a red PR before it cost a turn. Of 478 runs, 289 were skipped, mostly because the change
selected too many tests. Ten were red, and five of those were right. The runs flagged about 5% of
the landings that failed in CI.

### Tried and removed: a run before the turn

Do not rebuild this without a new reason to expect a different result. From 2026-11-28 to
2026-12-26, one waiting draft could start its CI run before its turn, stacked on the holder's
commit. On 2026-12-10, 4 of 85 turns had started one, because two runs at once rarely fit under
GitHub's limit of 20 jobs. In a replay of that day the mean time to a merge was 2407 s with it and
2383 s without it. It cost about 1,700 lines of code and tests.
