# Landing a Pull Request

`land.sh` merges a pull request and follows it to a verified deploy. One invocation arms the
merge, waits for master CI on the merge commit, waits on the promotion and on the hosts, checks
the health of what changed, and prints a `VERDICT:` line. The `land-after-merge` skill carries
the invocation and what to do for each verdict.

## Exit codes and verdicts

The first table lists each verdict, the cause or exit code that changes it, its `next=` word and
what the change waits on. The generator reads `scripts/lib/exit_codes.py` and
`scripts/deploy_tools/land_lib/outcome.py`, so a verdict added there appears here without an
edit.

--8<-- "assets/generated/fragments/land-verdicts.md"

Five `next=` words ask for a particular step:

- `done`: nothing is left for the landing. Still exercise the change itself.
- `wait:landing-clear`: run `cc-wait landing-clear`, then re-run the same `land.sh` command.
- `follow:land`: another landing of the PR is live. Wait on it with the `cc-wait land` command
  its verdict prints, and do not re-run `land.sh`.
- `fix-builder-and-rerun`: repair the host package builder (`probe.py builder`), then re-run.
- `operator`: the next step needs the operator, such as a `sudo` command or a soak failure to
  triage. Report it and stop.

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
  reconcile holds the host with this merge installed, or the host was held on an older version and
  this merge did not end the hold. A PR whose host package reconciles ends it, and so does the
  `homelab-updater --clear-hold` command the detail names (*Waiting for a host to apply its
  package*).

## `deferred`, `needs-manual-apply`, and what a hand still has to run

`deferred` (`LAND_GAVE_UP`, exit 75) means the landing gave up waiting and a re-run of
`land.sh` completes it: no promotion covered the merge commit in time (cause `promote-timeout`),
a host's package is not yet applied, or the health gate could not read its store (cause
`gate-unreadable`) or found its tree older than `origin/master` (cause `gate-stale`; see *The
health gate*). A host deferral whose updater timer is not armed
carries cause `updater-not-due`. `cc-wait land` ends the wait as `gave-up`, exit 3, for each
of those four causes, read from the `LAND-RESULT:` line rather than the note beside it. It ends
the wait as `deferred`, exit 4, for any other.

**Read every remediation line, not the first one.** One PR can reach two of these at once, for
example a rotated secret and a host package, and the verdict then prints one line per half.

`nothing-to-deploy` also covers a PR that reaches only a setup role: nothing applies it on its
own (*The promotion wait*).

One thing sits in the position of needing a hand:

- **A rotated secret with a copy outside the repo.** Every reader in the tree takes the secret's
  one file, so the promotion and each host's package carry a rotation to all of them, and the
  landing ends `settled`. The landing compares each changed file's ciphertext across the PR's own
  range, without decrypting, and names what is left
  (`scripts/secrets_mgmt/consumers.py:unapplied_keys`). That is a secret with a copy in
  `scripts/secrets_mgmt/consumers.py:OUTSIDE_THE_TREE`, such as the Sonarr and Radarr API keys Maintainerr stores, and a secret
  no file reads. It reads the readers at the merge commit, so one that another PR merged first
  counts. Without a readable range the landing names every secret file the PR touches, and ends
  `needs-manual-apply`. Run
  `uv run python scripts/secrets_mgmt/secret_rotation.py consumers <secret>` for who reads it.

## The command line

```bash
./scripts/deploy_tools/land.sh --pr <n> --arm-merge --await-merge --detach && cc-wait land <n>
```

This is the whole landing. `--detach` forks the landing and sends its output to a log, and
`cc-wait land <n>` waits on it (`land_lib/detach.py`, `land_lib/land_probe.py`). `--detach`
also resolves `--since` before the merge, so you do not pass it. `land.sh --help` prints the
flags, the exit codes and the verdicts.

Open the pull request first, as a draft, with `--fill` and a body file:

```bash
gh pr create --draft --fill --body-file <path>   # title from the commit, body from the file
```

The worktree-containment check judges a command by its text, so it can refuse a `--title` that
names `git`, `cd` or `worktree`. Keep the prose out of the command line. The body file carries
every `## ` heading of `.github/pull_request_template.md`: the `block-footguns` hook denies a
create or edit that skips one, and a bare `--fill`. A pull request that has to show a CI result
before anyone lands it is marked ready with `gh pr ready <n>`.

**Waiting.** `cc-wait` waits at most 570 s, then exits 75 with the command that resumes the
wait. Re-run that command, never `land.sh`. A task that comes back "stopped because the system
is running low on memory" was reaped, not failed, so re-run the same command: the landing leaves
a `MERGED` pull request merged. The landing runs outside the caller's process tree, so a killed
Bash call does not stop it. A landing started from a systemd user unit moves into its own
`land<pr>-<pid>.scope`, which the log's first line names. Stop that scope to stop the landing.

**Without `--detach`, redirect stdout and stderr to a file.** A backgrounded Bash call hands the
script a non-blocking pipe, and a write that finds it full raises `BlockingIOError`. Nothing
wakes the session when such a landing exits, so do not end your turn on it.

**Logs.** A detach log sits in `$CLAUDE_JOB_DIR/tmp`, or in `/tmp/homelab-landings-<user>`
without one. It is kept until the next reboot or 10 days, whichever comes first
(`hosts/components/claude-code/tmpfiles.d/homelab-claude-tmp-age.conf.j2`). A fan-out batch's
logs sit in the `<checkout>-fanout-<batch>` subdirectory (`detach.batch_log_path`), which
`place clean` does not remove. `land.sh --detach` lands nothing when its log directory is a
symlink, not a directory, or owned by another user.

**Before the merge, a stale checkout re-runs the landing from a fresh one without asking**.
`land.sh` runs the code of the checkout it lives in. When that code is older than master's
landing code, the landing runs its own arguments from a fresh checkout of `origin/master`, and
that landing merges the pull request and records the verdict. After the merge, a stale checkout
hands the grading to a fresh one the same way (`land_lib/classify.py`, `land_lib/fresh.py`). A
re-land, which is a landing that finds its pull request merged, also compares the commits master
took after the merge. `--fresh` forces a fresh checkout from the start.

Three landings still end `refused` before the merge, with nothing merged:

- **A lander unit's landing**, cause `checkout-behind`. Re-run it once `homelab-checkout-sync`
  has fast-forwarded the primary checkout, which it does every 10 minutes.
- **A fresh checkout's landing** that master's landing code moved past again. Re-run the same
  command.
- **A landing whose comparison git could not make.** Re-run it with `--fresh`.

## Arming the merge

- **`--arm-merge` readies the merge inside the script.** A bare `gh pr merge` raises a
  permission prompt, which an unattended session cannot answer.
- **`land.sh` merges every pull request directly and never arms GitHub's auto-merge.** The merge
  is pinned to the head SHA that `await_ci` read green. Ruleset 27167149 lets only the admin
  role and Renovate update master, and auto-merge applies no bypass, so `gh pr merge --auto`
  leaves a pull request `BLOCKED` with every check green.
- `--arm-merge` needs `--await-merge`. It refuses a `CHANGES_REQUESTED` pull request. The arm is
  idempotent, so re-run the same command after a `merge-conflict` or `merge-timeout`.
- `--subject` overrides the squash commit's subject. The pull request's title is used otherwise.
- **The arm refuses a body or a commit message whose closing keyword is not its own `Closes #N`
  line.** GitHub closes an issue named after `close`, `fixes` or `resolved` however the sentence
  reads. For the body, reword it with `gh pr edit <n> --body-file`, then re-run the same
  command. For a commit message, reword the commit on a fresh branch and open a new pull request
  from it. Do not force-push.
- **The landing closes a closing reference that GitHub left open**
  (`land_lib/closing_refs.py`).
- **A settled landing repeats the pull request body's `Check after the deploy:` line** as
  `check owed:` (`land_lib/owed_check.py`).

### What limits an unattended landing

- **`LAND_REQUIRE_AUTHOR=<login>`** makes the arm refuse a pull request by any other author.
  `renovate-agent-land@.service` sets it to `app/renovate`. `--any-author` lifts it for a
  session that is allowed to merge the pull request. The unattended agent never passes it.
- **A landing policy** is checked before any merge call (`land_lib/policy.py`). Any of four
  settings switches the policy on: `LAND_REQUIRE_BRANCH_PREFIX`, `LAND_APPROVAL_PATHS`,
  `LAND_REQUIRE_HEAD` and `LAND_REQUIRE_APPROVAL`. A landing that sets none of the four is
  unchanged, and `--any-author` lifts none of them.
    - `LAND_REQUIRE_BRANCH_PREFIX` requires a head branch in this repository, under the prefix,
      that targets `master`.
    - `LAND_APPROVAL_PATHS` names a file of paths, and a pull request that changes one is
      refused. The same setting refuses a change to code that `land.py` imports, or that could
      come to run on import (`policy.py:shape_hits`).
    - `LAND_APPROVER` names a GitHub login whose approval of the head SHA lifts that refusal.
    - `LAND_REQUIRE_HEAD` names the only head SHA the landing accepts.
    - `LAND_REQUIRE_APPROVAL` makes every landing need the approval, whatever it changes.
- **`homelab-claude-land@<n>.service`** sets `LAND_REQUIRE_AUTHOR`,
  `LAND_REQUIRE_BRANCH_PREFIX`, `LAND_APPROVAL_PATHS` and `LAND_APPROVER` for the `claude` agent
  user's pull requests. That user's `land.sh` starts the unit and reports its result
  (`land_lib/handoff.py`).
- **`--verdict-file <path>`** writes `PENDING`, then the landing's result, for a unit to hand on
  to the agent that started it.

## The landing turn

One landing at a time, across both hosts, holds the landing turn between its CI run and its
merge. `docs/internal/landing-architecture.md` says how the line, the
batch and the split of a red batch work. [CI Speed and Limits](../ci/ci-throughput.md) says why
CI runs this way.

- **A draft runs no CI.** Its one run happens inside the turn, on the master it merges into, so
  master's own run proves the tree and skips. A pull request opened ready has a run of its own
  at every push.
- **The turn is first come, first served.** A single-task landing goes ahead of the bulk
  landings of a fan-out or a milestone that asked less than an hour before it
  (`land_lib/core/queue_machine.py:BULK_BEHIND_NS`).
- **The holder tests drafts with its own.** It stacks up to
  `land_lib/core/queue_machine.py:MAX_STACKED` pull requests, its own included, in one CI run,
  and merges them behind its own. Your landing then prints `the landing that holds the turn
  merged PR #N with its own`. `LAND_BATCH=0` stops one landing forming a batch.
- **A red batch splits itself.** The holder's own run finds out whether its pull request was the
  red one. The others then go back to the line, or each lands alone with a run of its own.
- **A stale green head rejoins the line as a draft.** When master moved past the run that tested
  a ready pull request, the landing converts it to draft and updates its branch. It leaves a
  head that conflicts, is approved or is named by `LAND_REQUIRE_HEAD`.
- **A stale head that reaches the merge is refused when master changed one of its paths**
  (`stale_base.refuse_stale_overlap`). Re-run `land.sh`, which updates the branch. For an
  approved head, rebase and get a new approval. When master changed none of its paths, the head
  merges, and master's run tests it.
- **A conflict ends the landing `merge-conflict`**, even while it waits in line. GitHub's merge
  follows no rename, so a pull request that edits a file master moved conflicts although a local
  `git merge` is clean.
- **A rate-limit wait gives the turn back**, and the landing asks for it again afterwards.
- **The turn is not a safety gate.** A landing that waits `merge_timeout` for it, or that cannot
  reach daniel-box, goes on without it.

### The landing slots

At most 6 landings poll GitHub between their merge and their verdict (`land_lib/slots.py`). The
limit drops to 1 while the core quota is low. A landing that waits too long for a slot goes on
without one, and its log says so. `lslocks | grep homelab-land-slot` on daniel-box lists the
holders.

### One landing of a PR at a time

`land.sh` refuses a second landing of a pull request while one is live, across both hosts and
every user (`land_lib/pr_lock.py`). The second call ends `VERDICT: refused`, exit 75,
`cause=landing-live`. It merges nothing, and its verdict names the live landing's host, pid,
user and log. Wait with the `cc-wait land <n> --log <log>` command it prints. A landing that
hands its grading or its turn to a fresh checkout (`land_lib/fresh.py`) keeps the lock, and the
checkout's landing takes none. The lock ends with its landing's process, so a landing that died
blocks no re-run. The lock is not a safety gate: a landing that cannot reach daniel-box goes on
without it.

### Rules that refuse a merge

**Two rules bar a merge inside the landing turn.** A landing checks them when a draft
takes the turn, before its CI run, and again just before the merge. No landing waits out a
bar: a refused one exits 75 with `VERDICT: refused` and merges nothing. Re-run the same
command once the rule clears. `queue_machine.schedule` owns the rules, as one pure function.
`slots._ask` reads what it asks for, and each read that fails bars nothing.

- A PR that changes what Flux applies is refused while `DEPLOY_HOLD` reads anything but
  `none`. Such a PR changes a k8s role, a file under `secrets/values/` or `k8s/services.yml`
  (`live_limit.kind`).
- The same PR is refused inside the no-promotion window around the weekly reboot while
  another landing holds a slot, so one landing at a time waits out the window.

The window's rule counts only the landings that hold a slot. A landing gives its slot up once
`promote_lib/wait.py:land_wait` reads its merge commit's `digests.json` and the changed set reads
`homelab` alone, because it gates no tag. It waits on to its verdict without the slot, and
still ends `deploy-failed` on a hold or a failed promotion. A landing whose changed set names
a tag, or is not read yet, or is widened because a `digests.json` is missing or unreadable,
keeps its slot. The operator ruled this on 2026-11-28
([#10538](https://github.com/DanielH2018/server/issues/10538)).

A batch leaves out a draft these rules bar, and inside the window it leaves out every k8s
draft, because the holder merges its members before any of them holds a slot. A k8s PR
can still pass while another landing is between its merge and its step 1, because the rule
counts slots only. When daniel-box does not answer, the slots are on the landing's own host.
A
lander unit has no retry, so the refusal pages through its unit.

**A PR whose commit must deploy alone does not hold other PRs back.** It takes the turn in
its order, and no landing waits for its verdict. It can share a batch, except a PR that
changes the `longhorn` or `metallb` role (`queue_state.NO_BATCH`): CI judges a batch as one
diff, and `cluster_pins.py` refuses a pin bump beside any other change. `promote` isolates the
commit instead: it promotes what merged before the commit, then the commit alone, then the
rest (`docs/deploy/flux-deploy-plane.md`, *A serial commit deploys alone*). A failure of that
promotion therefore still reaches no other PR's verdict, except through the `DEPLOY_HOLD` it
sets.

Until 2026-12-25 `land.sh` isolated such a PR with a serial lock. The operator ruled on
2026-12-24 that `promote` isolates the commit instead, so other PRs keep merging.

## The merge wait

`--await-merge` polls the pull request every 30 s until it is merged, and every 10 s while the
landing holds the turn. A pull request still open after 92 minutes exits `LAND_GAVE_UP`, and the
reason is on the pull request. A landing that updates the branch waits that long again from the
update.

The wait ends early in these cases:

- **The pull request conflicts** (`merge-conflict`), after two `CONFLICTING` polls in a row.
  Rebase onto master, push and re-run.
- **A required check fails** (`pr-ci-red`). `await_ci.py` owns the verdict, because GitHub shows
  only `BLOCKED` (`land_lib/failing_checks.py`).
- **A check is stuck** (`merge-timeout`). A check still pending in a completed suite never
  finishes. Push an empty commit to the branch, then re-run (`land_lib/stuck_checks.py`).

The wait repairs two other stalls itself, once per head (`land_lib/stall.py:step`). It converts
a ready pull request whose only run skipped as a draft to draft and back. It re-runs the newest
cancelled run of a head whose every check finished with no verdict. A second stall ends
`merge-timeout`. When the conversion fails and leaves a draft, push, or run `gh pr ready <n>`.

**A pull request that bumps a forward-only pin merges only through the pin gate**
(`land_lib/pin_gate.py`). For `k3s_longhorn_version` or `k3s_metallb_version`, the gate refuses
while `DEPLOY_HOLD` reads anything but `none`, or while (`last-good`, master tip] already changes
the same pin. It then runs `runbook_gates.py longhorn-upgrade` or `metallb-upgrade`, and on a
pass posts the commit status `homelab/upgrade-gates`. `promote` holds the bump without that
status, or with one older than six hours. A merge made outside `land.sh` bypasses the gate:
`land.sh --regate <pr>` then re-runs it and re-posts the status. The [Longhorn upgrade
runbook](../../recovery/upgrades/longhorn-upgrade.md) has the operator-only fix-forward after a
failed bump.

## The CI wait

**Do not hand-poll CI and do not hand-merge.** `await_ci.py` reads master CI through
`hosts/lib/ci_verdict.py:ci_verdict`, as `homelab-checkout-sync` and the builder do, so their
verdicts agree. An empty or incomplete check-run list is pending, never green.

`cancelled`, `stale` and `skipped_by_concurrency` mean *no verdict for this SHA*, never *this
SHA is bad*. `_CI_NO_VERDICT_CONCLUSIONS` in `hosts/lib/ci_verdict.py` is the list. A cancelled
run still runs the `prek` gate job, and `ci_verdict` leaves that failed gate out unless a need
in the same run failed outright. A commit whose merge another followed at once reads `cancelled`
permanently. `await_ci.py` then follows the tip, once the merge commit is an ancestor of it, and
logs `<sha> has no verdict (cancelled/stale) — following the tip <tip>`. That line is normal.

When GitHub never ran CI for the merge commit, `await_ci.py` takes the verdict of the nearest
descendant on master whose CI finished. A red descendant ends the wait red. The landing still
deploys its own merge commit (the `DECIDED:` marker on `descendant_verdict`). The wait is on the
merge commit, not on the tip, because `promote` publishes the newest green commit.

**`ci-unproven` means that no re-run converges.** `promote` refuses a commit without green CI,
and a dispatched CI run starts no promotion. The verdict line prints the way out:

- No commit from the merge commit to the tip has a CI run: run
  `gh workflow run ci.yml --ref master`. Once that run is green, run the `promote` dispatch
  below, then re-run `land.sh`.
- A red descendant stands before a green one: run the `promote` dispatch, once the tip is green.
- A red descendant, and no CI run for the tip: run `gh workflow run ci.yml --ref master`, then
  re-run `land.sh`.

```bash
gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
```

**To read why a run went red, start with `ghread run failures <run-id | SHA | --pr n>`.** To
grep a raw log, match `##[error]`, not `::error`: each step's header prints its script source,
guard lines included. `scripts/dev/ci_failures.py` surveys red runs over a date range.

## The promotion wait

Every `containers_list` entry is in `k8s/services.yml`, so `promote`
and Flux apply every tag, and a change to a host's package waits for that host
(`scripts/deploy_tools/land_lib/host_wait.py:wait_for_hosts`). A `--tags` value that names no k8s
entry at the merge commit ends the landing `deploy-failed` with the cause `tag-miss`, because
nothing would apply it.

A landing waits on the promotion for a PR's k8s tags, on the host wait for a host package,
and on the health gate, and nothing else. **A PR that reaches only a setup role waits for master CI, then ends `nothing-to-deploy`**,
because nothing applies a setup role on its own.

**It scopes the derivation to the PR's own file list rather than a SHA range**, so another session's
merged work is not swept in. `gh` paginates that list at 100 files, so it falls back to
the diff from `--since` to the merge commit when the count disagrees — the only reason `--since`
exists. That range is wider than the PR, which is the safe direction, and the promotion's changed
set still names the k8s tags it gates. `--tags` replaces the tags the PR's paths derive, and
the changed set's own tags still join it.

### Which landings wait on promotion

**The changed set names the k8s tags the landing gates, not the PR's paths.** The promotion step
reads the k8s entries at the merge commit (`land_lib/promotion.py:split_k8s`), drops the derived
ones and keeps those `--tags` named. It then adds the changed set's tags, so a shared template
or an inventory edit gates exactly the tags whose render moved. A `cluster-vars` change moves
the footprint of every substituting tag.

**A PR that leaves the bundle as it was does not wait.** After master CI is green, the landing
renders the bundle at the merge commit and at its first parent (`land_lib/bundle_moved.py`).
Equal bundles mean that Flux has nothing of the PR's to apply. The landing waits anyway when:

- `--tags` named a k8s tag
- GitHub truncated the PR's file list
- the PR changes code, a pin or a dependency that `promote.yml` runs with (`runs_in_promotion`),
  because the promotion is the first run of that change
- a snapshot or a render failed

`promote_lib/wait.py:land_wait` reads the cluster every 30 seconds. It waits on `homelab` and on
every Kustomization whose `footprint` differs between the merge commit's `digests.json` and that
of the newest published ancestor of its first parent. It does not wait for a Kustomization that
a later commit removed. It ends in one of these ways:

- **`settled`.** Each expected Kustomization is Ready on the merge commit or on a descendant R.
  When the set names a tag, R also carries a `flux/soak` `success`. The health gate follows.
- **`deploy-failed`, cause `soak-failed`.** R carries a `flux/soak` failure. This read-only
  command names the services:
  `kubectl -n flux-system get pods -l app=soak -o jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'`.
  `verify` then holds R (`docs/recovery/drills/volume-snapshot-drills.md`, *Choosing the
  branch*). The wait goes on past a failure that the `soak` Kustomization's `Ready` condition
  does not confirm, such as one a replaced `kustomize-controller` pod posted.
- **`deploy-failed`, cause `promote-held`.** `DEPLOY_HOLD` reads anything but `none`. Clearing
  it is the operator's decision. The line names the held SHA and says whether a failed name is
  one of this PR's services.
- **`nothing-to-deploy`, exit 0.** Every tag Flux applies for the PR is suspended in the merge
  commit's `digests.json`. The suspend takes hold only once `last-good` carries it, so check
  that `probe.py landing` shows `last-good` at or past the merge commit. When only some tags are
  suspended, the wait settles on the rest. When the PR also owes a hand apply, the landing ends
  `needs-manual-apply` instead. A PR that changes a host package goes on to the host wait.
- **`deferred`, cause `promote-stopped`, exit 75.** The merge commit's `promote` run stopped at its
  CI wait, and the commit's CI passed afterwards. Nothing promotes the commit until the next merge,
  so the wait ends at once and prints the `promote` dispatch
  (`scripts/deploy_tools/land_lib/stopped_promotion.py:stopped`). Dispatch it, then re-run.
- **`deferred`, cause `promote-timeout`, exit 75.** No promotion covered the merge commit within
  twice the promote timeout (`scripts/deploy_tools/promote_lib/wait.py:LAND_WAIT_TIMEOUT_S`), or
  within twice `verify`'s wait on the `soak` Kustomization's `timeout`, whichever is later. That
  time counts again from each poll that reads a verification of an earlier commit in flight.
  Look first at the `promote` workflow's failed `publish` jobs.

A lander unit sets `LAND_DEADLINE`, the seconds after which the landing must print its verdict.
`hosts/tests/repo_crons/test_lander_deadlines_cover_the_soak.py` fails when a published bundle
outgrows it. Raise `LAND_DEADLINE` and every bound above it then. Inside the no-promotion window
around the weekly reboot `decide` defers every promotion, and a lander unit's
`LAND_WINDOW_GRACE` extends the cap.

A read that fails keeps the wait going, and an unreadable Kustomization list never reads as
`settled`. One case ends the wait at once: a host with no kubectl or no readable kubeconfig ends
it `deferred`, cause `gate-unreadable`. Give the user a kubeconfig, then re-run.

`land.sh` runs from the checkout it lives in. One read asks about the primary checkout: the tag
list derived from the diff, which a truncated file list falls back to.

### A PR that adds an edge beside a change is refused before it merges

CI's **Render-diff gates** step, in the `pr_gates` job on pull requests only, runs
`scripts/validate/render_diff_gates.py --base HEAD^1`. It renders the cluster at the base and
at the merge commit with `homelab-render cluster`, each side with its own tree's renderer. A
tag counts as changed when its `cluster/<tag>/` output moved. The gate refuses four shapes,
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

## Waiting for a host to apply its package

A PR that changes a path under `renderer_lib/host_inputs.py:HOST_INPUTS` is a host candidate.
After master CI is green, the landing renders every host package and shared package at the merge
commit and at its first parent, and waits on the hosts whose own debs differ
(`land_lib/host_shared.py`). A failed render makes every host a target. When no host differs,
the landing ends `nothing-to-deploy`. A PR with host targets and no service tag deploys nothing
in the promotion step.

The host step, `host_wait.wait_for_hosts`, reads Prometheus. A host settles when
`homelab_host_applied_info` covers the merge commit and `homelab_host_reconcile_ok` is 1. A host
the merge reaches only through a shared package settles on `homelab_package_installed_info`.

- **`homelab_host_reconcile_ok` 0** ends the landing `deploy-failed`, cause `reconcile-held`,
  and names the host's `homelab-updater --clear-hold` command. A host held on an older version
  of its package tries this merge once (`docs/deploy/host-packages.md`, *What a held host still
  installs*), so the landing waits for that try up to the wait's limit.
- **`deferred`** covers two cases: the host's package at the first parent ships no enable link for
  `homelab-updater.timer`, or the host is still unsettled 21 minutes after the wait's first query
  (`land_lib/host_wait.py:HOST_LIMIT_S`). When a failed reconcile on the builder's trial host holds
  the other hosts' packages back, the line names that host.
- **`unbuilt`**, exit 75: no published `homelab-<host>` version covers the merge, and the builder
  reports a reason other than `ok`, `canary` or `no-green`. Read `probe.py builder`, fix the
  builder, then re-run.

For a missing enable link, wait until `homelab_repo_published_info` shows the merge commit. The
operator then starts the updater on that host, and you re-run the same `land.sh` command:

```bash
sudo systemctl start homelab-updater.service
```

All four hosts ship the link, so this case reaches only the merge that first adds a link for a
new host.

## The health gate

The gate renders from a detached worktree at `origin/master`, so it knows a role that the
primary checkout has not pulled. It grades each tag of the changed set with
`probe.py health <tag>`. It reads what the soak does not: a fresh `probe_success` for each
ingress route, and a CronJob's last run.

- **A store it cannot read, or a rollout in progress,** is asked again for up to 5 minutes
  (`health_verdict.GATE_RETRY_S`). A store still unreadable ends the landing `deferred`, cause
  `gate-unreadable`. A rollout still unfinished ends it `unhealthy`.
- **Master moving while the gate runs** ends the landing `deferred`, cause `gate-stale`. Re-run
  `land.sh` for either deferral.
- **Run a gate by hand from the primary checkout.** The `block-footguns` hook denies
  `probe.py health` from a linked worktree that is behind `origin/master`.

**Verify the change, not just the workload.** The `VERDICT:` line gates the rollout and the 180 s
restart window. It cannot see whether your change took effect.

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
  earlier `unhealthy` landing of the tags it gated on the deploy UI (`outcome.REGRADED_BY`).

## `nothing-to-deploy`

Decided from the PR's file list right after the merge, before any CI wait: a PR that reaches no
service tag, no plane a hand applies, no host package and no path outside documents and tests has
nothing to wait on. A PR that reaches a setup role is a path outside both, so it waits for master CI,
then ends `nothing-to-deploy` in the promotion step: the host package
applies the role, and the host wait covers a change to a host's package. So does any PR whose
bundle renders the same as its first parent's (*Which landings wait on promotion*). The one exception to the early
decision is a file list GitHub truncated, which is derived from the diff in the promotion step.

**A document under a role is not a manual apply.** A `.md` — a role's `CLAUDE.md`, a
`README.md`, one under `files/` — maps to no role and to no plane, because no playbook applies
prose. Landing PR [#1696](https://github.com/DanielH2018/server/pull/1696) ended `needs-manual-apply` for a role whose only changed file was its
CLAUDE.md, and asked for a full deploy of every role. `lib/role_paths.py:role_for` maps no `.md` to a role, and
`land_tags.quiet_paths` drops a `.md` under the setup plane before any diff is read.

**A role the PR itself registers is not one either.** Which tags exist is read at the MERGE
COMMIT (`land_tags.service_tags_at`), not from a checkout — a `containers_list` entry added by
the same PR is absent from the primary checkout until `homelab-checkout-sync` fast-forwards it.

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
    - `updater-not-due` beside `deferred`: a host's updater timer is not armed, so the detail
      names the updater's start command.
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
    - `needs-approval` beside `refused` and exit 77: the landing policy needs the operator's
      approval, and the operator's latest review does not approve the head, so
      `next=operator`. No other ending exits 77, so `homelab-claude-land@<n>.service` lists
      it in `SuccessExitStatus=` and ends inactive, not failed.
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
- `next` is what the session that ran the landing does next (`land_lib/outcome.py:NEXT`).
  *Exit codes and verdicts* lists it for each verdict. `cc-wait land` ends its detail with
  `; next=<action>`.
- `needs` is set beside cause `checkout-behind` only. It is the newest master commit that
  changed landing code, so a checkout at or past it holds all of master's landing code, even
  when newer commits sit on top.

Only `land-wait` can compute `hold_owner`. It holds the raw hold value and the PR's own
services together. The ledger's tags are widened with every tag the promotion carried before
the line is written, so an owner worked out from them would blame this PR for another PR's
failure, which is the wrong blame.

### A PR that merged behind a hold

Clearing `DEPLOY_HOLD` starts no promotion. `promote.yml` runs on a push to master
and on a dispatch, such as the one `homelab-promote-window-end.timer` sends when the reboot
window ends. A variable write is neither.
The next promotion covers the merge whichever commit starts it: `promote.py decide` ignores
its trigger and walks master from its tip back to `prod`, so it promotes the newest eligible
commit, and that commit descends from the merges the hold stopped.

A re-run of `land.sh` on the merged PR starts no promotion either. `--arm-merge` is a no-op
on a merged PR, and the landing goes straight to the promotion wait and then the health
gate. So the re-run is what verifies the merge, and it needs a promotion to wait on:

- When master has taken a later merge since the hold, that merge starts the
  promotion and the re-run settles on it.
- When nothing has merged since, the re-run waits `LAND_WAIT_TIMEOUT_S` and ends `deferred`,
  cause `promote-timeout`. The operator who clears the hold also dispatches `promote` for the
  tip, as *Clearing a hold* in `docs/deploy/flux-deploy-plane.md` says:
  `gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>`.

The command to re-run is the one the landing started with, after `cc-wait landing-clear`
ends 0.

## The annotation, and the Landings board

Every run sends one logfmt line to syslog on exit, under the `landing-annotation` tag: the PR,
the merge SHA, the verdict and the seconds of each phase (`wait_merge`, `wait_ci`, `deploy`,
`total`). `turn_wait` is the wait for the turn, `batch` counts the PRs one run tested, and
`batched` is the time a landing spent in another landing's batch (`land_lib/ledger.py`).
`probe.py queue-wait` reads `turn_wait` less `batched`
(`docs/internal/landing-architecture.md`, *Queue wait*). A usage error annotates nothing.

Alloy ships the line to Loki, and the **Landings** Grafana board plots it:

```bash
uv run python scripts/diagnostics/probe.py loki-query '{job="syslog"} |= "event=landing" | logfmt'
```

Each state a landing enters writes one more line, `event=land_transition`, and rewrites its state
record, `/run/lock/homelab-land-line/<pr>.<uid>.state` on daniel-box. A landing that hangs or
dies therefore leaves its history (`land_lib/transitions.py`):

```bash
uv run python scripts/diagnostics/probe.py loki-query '{job="syslog"} |= "event=land_transition" | logfmt'
```

A landing that reads a `DEPLOY_HOLD` barring k8s PRs writes `event=land_hold` at each such read.
