# CI Speed and Limits

GitHub runs at most 20 hosted jobs at once for this account, and one full run of `ci.yml` is more
jobs than that. CI stays under the cap in four ways: a job with nothing to do takes no runner, a
run tests only the modules its diff can affect, landings share one run through a merge queue, and
the slowest jobs are split into legs. Because of them a job waits seconds for a runner, and run
time sets a landing's wait.
This page says how each works and which limits it has.

CI has no self-hosted runner and no paid GitHub plan
([below](#no-self-hosted-runner-and-no-paid-plan)).

## What the cap costs

- **A job waits seconds for a runner.** In 41 green full PR runs from 2026-12-26 to 2026-12-30,
  701 jobs waited 6 s at the median and 99% of them at most 102 s. The median run took 215 s.
- **The hosts cannot replace the hosted pool.** daniel-box and daniel-server hold about 15 idle
  cores between them, against the 80 cores of 20 hosted runners. daniel-box is also bound by
  memory ([Claude Batches Run on the Hosts](../../adr/0027-fanout-batches-stay-on-host-cgroups.md)).

## When a job may skip at job level

A job with a false job-level `if:` reads `skipped` and takes no runner. A job that skips its
steps one by one still waits for a slot.

**The `prek` gate passes a skipped need on two paths only.** The first is the proven path:
`prove` says the pushed tree was tested, and every dependent skips. The second is a job that
reads the build's artifacts and has nothing to run. That job skips, `host_packages_build`
succeeds, and the build's output says `false` for it: `run-cases` for the cases legs and
`arm64-tools` for the arm64 job. Any other skipped need fails the gate, because GitHub reads a
skipped required job as a pass.

**`host_packages_build` decides whether a case has anything to run.** Its `run-cases` output is
true on a `workflow_dispatch` run, and when the render reports `changed` or `cases`. The cases
legs skip at job level on it. `k3s_download` skips on `k3s-download` instead, which is true on a
dispatch and when the diff changes `hosts/bootstrap-host.sh`, where the k3s version is pinned. A
change to the case's own code starts no run of it. On a push, the render compares the head with the
same green ancestor the `pytest` legs select against, so a package that a red parent broke still
shows as a change. That ancestor can be several commits back, and the upgrade cases then start
from an older package version. A push with no green ancestor in reach reports `cases` whatever
differs. `host_tools_arm64` skips when `arm64-tools` is not true, and a dispatch runs it whatever
was built.

**`jobs_verdict` applies the gate's rule without the outputs.** A check-run does not carry a job
output. `hosts/lib/ci_verdict.py:jobs_verdict` therefore passes a build reader that skipped beside
a build that succeeded, and relies on the workflow for the rest: a reader's own `if:` must skip
it only on the build's output. `jobs_verdict` decides only while the gate job has not concluded,
and it believes a concluded gate.

**GitHub lists a skipped matrix job once, under the job's own name.** A matrix job that skips at
job level gets one check-run, named after the job and not after its legs: the `name:` template
with its expressions unexpanded, or the job id. `jobs_verdict` reads that check-run as each leg
skipped, from `CI_SKIPPED_MATRIX_JOBS`.

**A host with an older package loses the early verdict, not the verdict.** Each installed host
package carries its own copy of `ci_verdict.py`. An older copy reads a skipped build reader as
`pending` and waits for the gate job's own conclusion.

**A required context in its own workflow may skip at job level on a draft only.** The
`flux-deletion-drill` job is a required context with no gate in front of it, so its skip is the
pass GitHub reads. On a draft that pass merges nothing: GitHub refuses to merge a draft, every
landing marks the PR ready first (`merge._mark_ready`), and the `ready_for_review` event in the
workflow's `types` starts the run that counts. `ci_verdict` takes the worst outcome per check
name, so once the ready run registers, the draft run's skip no longer decides. On a ready PR the
job still starts a runner and scopes itself out step by step. A `paths:` filter would leave the
required context waiting as `Expected`. A job-level skip would need an earlier job to decide the
scope, and that job takes the same slot.

**render-diff skips a draft at job level too.** It is not a required context, so the skip decides
no merge. It has a `paths:` filter, which GitHub evaluates against the whole PR diff on
`ready_for_review`. A person reads its printed diff before merge, not while the PR is a draft.

**The deletion drill runs its cases for a diff that can change what Flux deletes, and once a
week.** The scope step of `.github/workflows/flux-deletion-drill.yml` lists the files, and
`tests/repo/ci_workflows/test_flux_deletion_drill_scope.py` fails when a file that writes `prune`,
`deletionPolicy` or the prune label is on neither that list nor its list of exceptions.
`.github/workflows/flux-deletion-drill-weekly.yml` runs every case on master each Monday and
opens an issue when one is red. A change to zot or to the break-glass runbook is drilled by that
weekly run, not on its pull request. To drill such a change before it lands, run
`gh workflow run flux-deletion-drill.yml --ref <branch>`.

## A pull request runs the test modules its diff can affect

A pull-request run's `pytest` legs run a selection, and so does a push to master that is not
proven. A dispatch runs every module. A push is proven, and runs nothing, when a pull-request run
tested its tree on a good parent
([Pull Requests Run Only Affected Tests](../../adr/0036-a-selected-run-proves-its-tree-and-a-nightly-sweep-is-the-net.md)).

- **The table.** The affected-tests table holds, for each test module, the tracked files its own
  run resolved, the directories it listed, the paths it asked for and did not find, and the
  pathspecs through which it read git's index or a revision. A file that a git command such as
  `git show HEAD:<path>` could have read at a revision counts as a file the run resolved, because
  git takes it from the object store and no file open names it
  (`scripts/dev/affected_lib/pathspec.py:read_at_revision`). `scripts/dev/affected_tests.py record`
  measures a row by running the module alone under `strace`. The nightly job below records every
  row. The table is not in git ([below](#where-the-two-tables-are-kept)).
- **The selection.** `scripts/dev/pytest_shard.py --changed-since HEAD^1` diffs the merge commit
  against its base and asks `scripts/dev/affected_lib/table.py:select` which modules the diff
  reaches. A module with no row always runs. A module edited on master since its row was recorded
  keeps that row until the nightly job records it again. An added or deleted file selects a module
  that read git's index or a revision only when the path matches one of the module's pathspecs. A
  read the recorder could not narrow to pathspecs matches every path, so a module that made one at
  a revision runs on every pull request.
- **When the whole census runs.** It runs when the diff touches a path that decides what a run is,
  such as `pyproject.toml`, `uv.lock`, a `conftest.py` or `ci.yml`, and when a changed file is in
  no row. It also runs when there is no usable table: none was fetched, or the file is truncated,
  of another schema version or lacks a section
  (`scripts/dev/tests/ci/test_affected_table.py::test_a_table_that_cannot_be_trusted_selects_every_module`).
- **The legs.** The selection is packed into as few legs as keep each no heavier than a full
  sweep's leg, out of `pytest_shard.CI_LEGS`. GitHub fixes the leg count before any step runs, so
  the `pytest_plan` job plans the legs first: `pytest_shard.py --plan` runs the selection once and
  publishes the leg numbers, and the `pytest` matrix starts only those. A selection of no modules
  starts one leg, because GitHub fails a job whose matrix is empty, and that leg skips every step
  after its select step. A run with no base, and a run whose plan failed, starts every leg. A
  failed plan still fails the gate, so its run needs a rerun. The plan step and every leg diff
  against the same base, which `tests/repo/ci_workflows/test_ci_pytest_selects_affected_modules.py`
  checks for each event `ci.yml` runs on. Each leg passes the plan back to
  `pytest_shard.py --planned`, and the leg fails when its own selection fills more legs than the
  plan started. `scripts/dev/ci_slot_cost.py --recent 20 --pull-requests` counts the empty legs.
- **What a selection gives up.** A module can gain a dependency after its row was recorded. A pull
  request that changes the dependency then leaves the module out, and nothing runs it until the
  nightly sweep below. The operator accepted that cost.
- **A selected run proves its tree.** The `prek` gate records `ci/tested-tree` on the pull
  request's head whether the legs ran the whole census or a selection. The push run of the same
  tree would diff it against the same base, so it would repeat the pull-request run unless the
  tables were rebuilt in between. It skips every job when its parent is good, by the rule in the
  next bullet
  (`tests/repo/ci_workflows/test_ci_skip_proven_master.py::test_a_run_records_the_tree_it_tested_unless_it_was_proven`).
  A landing batch's run records its members the same way. Its selection comes from the diff of
  every member stacked on master, so it holds each module any one member can affect.
- **A recorded tree proves a push only on a good parent.** A selection leaves out whatever its own
  base broke, so a tree recorded on a red parent proves nothing. The parent is good when its
  `prek` gate passed, or when its gate has not failed and the parent is itself proven by this rule
  (`scripts/dev/tested_tree.py:push_is_proven`). The second arm keeps a landing batch cheap: its
  members reach master within a minute of each other, so a member's parent is often still running.
  A push on a red parent, or on an unfinished parent with no record, runs CI again
  (`scripts/dev/tests/ci/test_tested_tree.py::test_main_names_the_base_and_the_reason_for_an_unproven_push`).
- **An unproven push selects against the newest green ancestor.** Either master moved under the
  pull request, so no run tested the pushed tree, or the parent is not good. The `prove` job names
  a base, `scripts/dev/tested_tree.py:green_base`: the newest first-parent ancestor whose `prek`
  gate passed. The legs select the modules the diff from that base can affect. The base is not
  always the parent. A selection against a parent whose run is red would leave out what the parent
  broke, and master would read green with that module failing
  (`scripts/dev/tests/ci/test_tested_tree.py::test_main_names_the_base_and_the_reason_for_an_unproven_push`).
  A parent whose run has not finished is skipped the same way. With no green ancestor within
  `MAX_BASE_WALK` commits, or a lookup that fails, the push runs every module.

## Where the two tables are kept

CI and landings read two tables that no commit holds. The affected-tests table is above. The
runner weights table holds each module's seconds on a CI runner, which the shard split packs on
and `tests/xdist_width.py` sizes `-n auto` by.

- **The writer.** The `tables` job of `.github/workflows/pytest-sweep.yml` runs once a day. It
  fetches the stored tables, merges the seconds of three green master runs into the weights
  (`pytest_shard.py --refresh-runner 3`), records every module, and uploads both as the Actions
  artifact `pytest-suite-tables`, kept 90 days. It stores nothing unless the recorder's traced
  test passed first. A recording that gives rows to under 90% of the census is not stored
  (`scripts/dev/affected_tests.py:MIN_ROW_SHARE`).
- **The store.** An artifact, not an Actions cache, because `affected_tests.py select` reads it on
  a host with `gh` and a cache is readable only inside Actions. A reader takes only what a run of
  this repository's own master stored, since a fork can upload the same name from a branch also
  called `master`.
- **The fetch.** `scripts/lib/suite_tables.py` copies them into the gitignored
  `scripts/dev/suite_tables/`. One fetch is three REST calls. A fetch that fails or times out says
  so in one line and leaves no table, so every test runs and the legs split evenly.
- **One fetch a CI run.** `pytest_plan` fetches, then hands the files to the legs as the run's own
  artifact `pytest-plan-tables`, with their digest as a job output. A leg that cannot take them,
  or holds other ones, fails: legs packed from different tables would leave modules in no leg.
- **The stored form.** The affected-tests table holds `missing`, the import probes a module did
  not find, factored into import roots and dotted names
  (`scripts/dev/affected_lib/table.py:Missing`).
- **Age.** `scheduled_report.py watch`, which every scheduled workflow's report job runs, opens
  `The nightly test tables are older than three days` when the newest stored pair is older than
  `suite_tables.MAX_AGE`.
- **A dev checkout holds no table** until something fetches one:
  `uv run python scripts/dev/pytest_shard.py --fetch`. Without it `-n auto` takes one worker per
  selected module, up to the ceiling.

## pytest-testmon selects local reruns only

To rerun only the tests a local edit can affect, install the `local` dependency group and run
testmon:

```bash
TESTMON_DATAFILE=/tmp/testmondata-<worktree-name> uv run --group local pytest tests --testmon --testmon-forceselect
```

CI never loads testmon, because `local` is not in `default-groups` and the recorded table above
stays the CI selector. Never pass `--tmnet`.

- **Why not CI.** Testmon traces Python only. It misses shell and YAML inputs.
- **Cost.** The first run records and takes about twice as long as a plain run. An unchanged rerun
  takes seconds.
- **The pin.** `pyproject.toml` holds testmon at `>=2.4,<2.5`.
- **Why `--testmon-forceselect`.** `addopts` carries `-m 'not ui and not image'`, and a `-m`
  expression disables testmon's selection unless this flag is set.
- **One data file per worktree, outside the checkout.** Write the worktree's directory name in
  place of `<worktree-name>`, as a literal: a worktree session's Bash tool refuses a command with
  a shell expansion. The recording is not committed, and a session in another worktree never
  selects against it.

## A nightly sweep runs every module

`.github/workflows/pytest-sweep.yml` runs the whole suite on master's head once a day, on one
runner and with no selection. It finds a module whose row in the table is older than a dependency
the module gained, which no selected run is told to run. It has a 90-minute `timeout-minutes`.

- **It starts hours after its schedule.** The cron line says 01:30 UTC, and GitHub can start a
  scheduled run many hours late. A stale-row miss can therefore go unseen for more than a day.
- **It grades no commit.** No job in it carries the name of the `prek` gate, so
  `hosts/lib/ci_verdict.py:ci_verdict` never reads it and a red sweep holds no landing (the
  `pytest-sweep-result-cannot-grade-a-commit` row of
  `tests/repo/census_rows/test_census_rows_workflows.py`).
- **It reports through three issues.** `scripts/dev/scheduled_report.py` opens an issue titled
  `Nightly pytest sweep is red` that names the failed modules, comments on it while the sweep
  stays red, and closes it on the next green sweep. A sweep cancelled at its time limit counts as
  red and names no module. The two checks that are not pytest modules run in the `checks` job and
  the table rebuild in its `tables` job, and each result keeps an issue of its own, so a red check
  never holds the test issue open.
- **Its report job watches the other schedules.** Every scheduled workflow's report job also reads
  each reported workflow's newest scheduled run on master. A workflow whose run is older than its
  cron period plus a day gets an issue titled `Scheduled <workflow> runs have stopped`, which
  closes once a scheduled run is fresh again. A workflow GitHub has disabled never reaches its own
  report job, so the other workflows' report jobs watch it. GitHub's 60-day inactivity rule
  disables every schedule in the repository at once, and then no report job runs to say so.
- **It runs the tests marked `image` too.** `addopts` deselects them from every pytest run, and
  `image-leg.yml` runs them only on a pull request whose diff matches its `paths:` list. That list
  names the two roles under test, their tests and the image pins, and no shared helper the tests
  import. A second step in the sweep runs `-m image` over the whole
  tree after the suite, red or green, and appends to the log the sweep issue reads its failed
  modules from. The step needs Docker, so the sweep stays on a hosted runner (the
  `pytest-sweep-runs-the-image-tests` row of
  `tests/repo/census_rows/test_census_rows_workflows.py`).
- **It checks for duplicated blocks.** A step of the `checks` job runs `scb-check` over the
  non-test Python and fails on a duplicated block of 10 or more code lines that
  `scripts/dev/duplicate_blocks_baseline.txt` does not hold. The check runs here and on no pull
  request, so it spends no PR runner slot (operator ruling). `scripts/dev/duplicate_blocks.py`
  grades the report, and its docstring has the two commands that rewrite the baseline. A red run
  writes that baseline to the step summary, so a false hit or an accepted copy is added from
  there.
- **It runs the alert-rule tests with every rule in every group.** A pull request's run gives each
  test group only the rules it can observe. A second step of the `checks` job runs
  `scripts/validate/alert_rules.py --every-rule`, which also finds a rule that fails to evaluate
  on another alert's input.
- **It runs the suite in random order.** `uv run --with pytest-randomly` adds the plugin to this
  run only, so a test that depends on an earlier test's state fails here and in no leg. The log's
  header prints `Using --randomly-seed=N`. The seed fixes the collection order, but
  `--dist loadscope` hands modules to workers as each one frees up, so a rerun can put a polluting
  module on a different worker. To replay one order for the seed, run the whole suite serially
  with `uv run --with pytest-randomly pytest -n 0 --randomly-seed=N`. A single module cannot
  reproduce a dependency on state another module left behind.
- **It shares its tool installs with the pytest legs.** Both call `.github/actions/pytest-tools`,
  which holds the SOPS, age, apt-utils, busybox and dotfiles steps.
- **To run the whole suite on a branch,** dispatch it there:
  `gh workflow run pytest-sweep.yml --ref <branch>`. A dispatch off master reports nothing.

`scripts/dev/ci_slot_cost.py --recent 20` prints the slot-seconds that runs use.

## The pytest legs run on arm64

The x64 runners differ too much. GitHub gives an `ubuntu-26.04` job one of several CPUs, and the
slowest leg ends the run. On 2026-12-24 the six legs of the whole suite took 126 to 255 s on x64
and 80 to 161 s on arm64. Three rules come with arm64:

- **The x64 run is nightly.** daniel-box and daniel-server are x64, and `pytest-sweep.yml` runs
  every module there. The arm64 image ships no Chrome, so a test that loads a page in one skips
  in every pull request.
- **A tool the legs fetch needs an arm64 pin.** `.github/actions/pytest-tools` reads the block of
  the runner's architecture in `hosts/packages/homelab-tools/package.yml`.
- **`arm-caches.yml` keeps the legs' caches warm.** A pull request restores its own caches and
  master's, and no other master run sets the test toolchain up on arm64. Without a cache,
  `uv sync` compiles `common-expression-language`, which ships no arm64 wheel for Python 3.15. The
  workflow runs on every push to master. No test holds its cache keys equal to the legs', so make a
  change to the runner, the environment or the setup steps in both jobs. If the keys differ, the
  legs still pass, but they start with cold caches and take longer.

`pytest-sweep.yml` is the one writer of the pytest rewrite cache, and `ci.yml` legs restore its
newest entry through the `pytest-rewrite-<os>-` prefix.

## The bootstrap legs run three shards per release

`host_packages_bootstrap` runs three shards per release, and
`scripts/validate/validate_lib/bootstrap_plan.py` deals its seven builds over them, so no runner
builds more than three. A bootstrap leg ends well before the last `host_packages` leg. Add a shard
if a bootstrap case step grows past about 120 s or a bootstrap leg ends last.

A pull request that edits the test image's Dockerfile builds the image in each bootstrap leg.
That build takes about 120 s.

## The `hooks` and `host_packages` jobs run several legs each

**A run lasts as long as its slowest job, so each of the two slowest jobs is split into legs.**
`hooks` runs two and `host_packages` runs four. A job's legs share one check-run name, which
`hosts/lib/ci_verdict.py` lists, and `ci_verdict` takes the worst outcome per name. GitHub reports
a leg past its `timeout-minutes` as `cancelled`. `ci_verdict` drops a cancelled run only beside a
decided run of its name in another check suite, so a timed-out leg holds the verdict at pending
beside a sibling that passed.

- **`hooks` runs `validate-alert-rules` in one leg and every other hook in the other.** The
  matrix's `hooks` value is the leg's hook selection. A hook added to `prek.toml` runs in the
  second leg. The
  `ci-hooks-legs-run-each-hook-once` row of `tests/repo/census_rows/test_census_rows_workflows.py`
  fails when a hook runs in no leg or in both.
- **`host_packages` runs four shards of `case_groups.groups`.** `node_package_case` is one group
  per node, and each node has a shard with only short groups beside it. The fourth shard runs the
  other long groups.

**A test group evaluates only the rules it can observe.** `split_rule_test` gives each part of an
alert-rule test a copy of the rule file that holds the alerts its groups name and the recording
rules those read. It never splits a test group, so
`alert_conventions.evaluation_problems` fails a group that costs more than
`MAX_GROUP_EVALUATIONS` rule evaluations: its steps times its rule file's rules. Put a days-long
case in a weekly file.

**The cluster-bundle render and its scan run in `flux_roundtrip`, not the build job.** The cases
legs read nothing from either step, and they start only after the build job.
`.github/actions/gitleaks` fetches the release `prek.toml` pins for both jobs.

### What bounds a node's install, measured

- **`Container.trim_postinsts` excludes the inputs of two slow Ubuntu maintainer scripts**,
  `aide-common`'s and `rkhunter`'s `postinst`. No homelab package reads the `aide-common`
  snippets, and `rkhunter`'s `postinst` ignores a failed baseline. Every other maintainer script
  still runs, and so does every service start.
- **Every apt call in the node case skips Recommends**, as `hosts/lib/homelab-updater` does with
  `--no-install-recommends`. The test image pre-downloads the nodes' Depends the same way.
- **The case installs `dbus` with the node package, not in the seed.** Every Ubuntu server has
  `dbus` and `libpam-systemd`, and the minimal image has neither. `claude-agent-setup` runs
  `loginctl`, which needs `systemd-logind` and so the system bus. `BUS_PACKAGES` adds both to the
  package's own apt call. A bus that already runs when `polkitd` installs makes `polkitd` exit.
- **`cap_apt_retry_delay` caps the retry wait of `apt` at 1 s** for the cases that fetch from a dead
  source. The test image sets `Acquire::Retries "10"`, and apt otherwise doubles the wait up to
  30 s.
- **The first shard ends with `upgrade_path`, and no shard count shortens it.** The group is one
  chain of cases on one container. Splitting it alone would save only seconds, so it stays one
  group.
- **The 30 s settle is the largest fixed step left in each node group.** `SETTLE_SECONDS` in
  `node_package_case.py` waits for a forked service that dies, or for a restart loop, to show. A
  shorter wait gives up part of that check. The operator ruled on 2026-12-24 that the 30 s stay.
- **`case_seconds` times each install step**, so a case's `[DONE]` line names the three slowest
  steps. Both shard logs share one job name, so `gh run view --log` returns only one of them. The
  run's log archive (`actions/runs/<id>/logs`) holds both.

## The test image is pulled in the background

In each `host_packages` and `host_packages_bootstrap` leg, the `Start the test image for this
release` step runs `build-image.sh` right after checkout, so setup and the hand-off restore
overlap the pull. The `Build the test image for this release` step then waits for the pull and
exits with its code. While it waits, `tail --pid` streams the script's log, so a slow cold build
shows its apt fetches in the job log even when the job is cancelled. That step's duration is
therefore only the part of the pull left after the restore.

- **The image's large layer stays whole.** One 565 MB layer takes nearly all of the pull.
  Splitting it would not obviously help, and a change to the image costs a cold build of up to 40
  minutes on the first pull request.
- **A stalled cache segment ends as a miss after 2 minutes.** The hand-off action's restore sets
  `SEGMENT_DOWNLOAD_TIMEOUT_MINS` to 2, and the bootstrap cases then download each pin.

## Renovate opens at most two pull requests an hour

DECIDED: 2026-12-02, the operator ruled that `prHourlyLimit` in `renovate.json` drops from 4 to 2,
and the `before 6am` schedule stays. The first `ci.yml` runs of two Renovate pull requests take
about 10 of the 20 hosted runner slots, which leaves room for a batch run beside them. The
accepted cost is a slower drain of the rate-limited backlog. A CVE bump does not queue behind the
limit: Renovate skips `prHourlyLimit` for a vulnerability alert, and `vulnerabilityAlerts` in
`renovate.json` sets their schedule to `at any time`.

## A landing's run is the pull request's only full run

A PR stays a draft, and a draft runs no job. At its turn the landing updates the branch from
master and marks the PR ready, and the run that starts tests the PR on the master it merges into.
Master's own run then proves that tree and skips. Every rule in `scripts/deploy_tools/land_lib/`
applies to it, and so does every check a pull-request run makes.
[Landing a Pull Request](../landing/landing.md) has the turn and the line.

The queue is never what makes a merge correct. When master moves between a PR's run and its
merge, the trees differ, nothing is proven, and master's run selects again against the newest
green ancestor.

A landing updates the branch at its turn because GitHub builds the tree a pull-request run tests
when the PR's branch is pushed. Neither a ready flip nor a read of the PR builds it again.

### Who opens a draft, and what lands it

An author of a draft gets no hosted verdict until the landing. Sessions still run `prek` and
their tests on the hosts. With `LAND_BATCH=0` a landing forms no batch. Its draft still stands in
the line, so another landing can stack it.

- **A session** opens its PR with `gh pr create --draft` and lands it with `land.sh`.
- **A fan-out batch** leaves its PR a draft through the review, and its pipeline lands the draft
  (`scripts/dev/fanout_lib/review/review_ci.py:land_draft`). A landing that ends `pr-ci-red`
  resumes the batch's agent once, and the pipeline lands the PR again.
- **A daniel-server pipeline** lands only a PR that `own_surface.pr_problems` passes
  (`review_ci.pipeline_lands`). That rule holds a PR that changes the landing code, the fan-out
  tooling, `secrets/`, `.github/`, `.claude/` or the `claude-code` component, and one whose body
  names an operator step. A held PR stays a draft with no run until a person starts its
  `land.sh`. A CI fix that reaches a held path ends the batch `needs input`. A plain
  daniel-server batch stops at its PR.
- **A command for daniel-pi0 from daniel-server runs through daniel-box.** daniel-pi0 accepts no key
  from daniel-server, so `scripts/lib/ssh.py:ssh_argv` runs it through an ssh session on
  daniel-box.

### What happens to a ready pull request at its turn

The landing converts a green ready PR that master moved past to draft and updates its branch, so
it stands in the line (`stale_base.rejoin_line`). A PR that master moves past while it waits for
the turn gives the turn back once it takes it, and rejoins the line as a draft
(`merge.await_merge`). It holds no turn for its run, and a holder can stack it. The landing
updates the branch first, waits up to 60 s for GitHub to show the new head, and then marks the
draft ready. A PR that got its first run while the landing stood in line rejoins the same way when
master changed a path it changes.

A landing that ends `pr-ci-red` converts its PR back to draft when it marked it ready
(`batch_github.back_to_draft`). The fix push then runs no job, and the next landing gives the PR
one run at its turn. A fix pushed with no `land.sh` behind it gets no hosted run until one starts.

A landing-code PR may be a batch member. To land one with no batch, use `LAND_BATCH=0`. A merge
outside the turn during a batch's run breaks that batch.

`LAND_TURN_DIR` moves the turn's lock and line for a test that runs a whole landing.

### The limit on live landings

The limit exists because every live landing polls GitHub on one token. The limit is one count of
6 across both hosts (`land_lib/core/queue_machine.py:SLOTS`), held as lock files on daniel-box
beside the turn (`land_lib/slots.py`). The turn is the slot before the merge, and the holder never
waits for a slot while it holds the turn. Every landing, the holder and each batch member, takes a
counted slot after its merge and holds it to its verdict. A landing that waits for the turn as a
draft polls only a lock file, so any number can wait. A landing that cannot reach daniel-box
counts on its own host. [GitHub API Quota](github-quota.md) has the account-wide design.

### How a batch forms and merges

A landing that waits for the turn with a draft that has had no CI run that ran jobs stands in the
line. A ready flip is the one event that starts a member's short labelled run, and a PR that is
already ready has no flip left to make. A green PR converted to draft does not qualify by itself:
it needs a head whose only run skipped.

- **The line.** The line holds one file per PR in `/run/lock/homelab-land-line` on daniel-box,
  holding the head (`land_lib/line.py`). A landing refreshes its place on every poll and gives it
  up when the wait ends. A place with no refresh for two minutes belongs to a landing that died,
  and the next read of the line removes it. The holder of the turn writes what became of a PR
  into that PR's place, and a landing whose place reads `merged` stops waiting. A landing reads
  and answers only the places its own user wrote. For a landing on daniel-server that user is the
  one its ssh logs in as on daniel-box.
- **The batch.** A landing with a draft that takes the turn stacks more drafts from the line
  behind its own, up to six PRs with its own (`queue_machine.MAX_STACKED`, `land_lib/batch.py`).
  It builds the stack on GitHub (`land_lib/batch_stack.py`): a `queue/<its PR>` branch at master's
  tip, then one call to the `merges` endpoint for each head. It opens the batch's pull request and
  waits for its run. On green it labels and merges its own PR. It then labels every member and
  marks it ready, so their two short jobs run side by side, and takes the members in the order
  they were stacked: it waits for each one's jobs and squash-merges it. It writes `merged` into
  each member's place, and that member's own landing then follows the deploy as it does for a
  merge made elsewhere.
- **A second look at the line.** Landings started together stand in the line just after the first
  of them read it. So a landing that formed no batch reads the line again after it updates its
  branch and before it marks its draft ready, and batches the drafts that stand there
  (`merge._second_look`).
- **Who may be stacked.** A landing stacks only the heads it would have been allowed to land. It
  runs its own checks on each member, the landing policy included, and it stacks only landings of
  its own user. A PR that changes a forward-only pin's role joins no batch, because the
  cluster-pin gate refuses a pin bump that shares its PR. A member merges under its PR's title.
- **Landing code.** A landing compares its own code with master once, when it forms the batch
  (`classify.code_lags_master`), not before each member's merge: until the last member merges,
  master moves only by the batch's own merges, and the batch's run tested those. A holder whose
  code is older hands the turn to a landing of its PR from a fresh checkout of origin/master,
  which forms the batch (`turn.HandOver`). The new landing inherits the turn's locked descriptor,
  so no other landing takes the turn in between. A turn held over ssh, a lander unit's turn and a
  turn already handed over are not handed on: that holder lands its PR alone.
- **No push.** A `merges` call makes a commit with two parents where the squash merge makes one,
  and both make the same tree. A head that conflicts with the PRs before it answers HTTP 409 and
  stays in the line.
- **The label.** A labelled run on a head that carries a record skips every job and compares no
  tree, so these rules hold it. A PR is labelled only by the landing that holds the turn and means
  to merge it, and only at the head the batch stacked. A member is labelled only once the holder's
  PR has merged and while master is that merge commit. It merges only while master is the commit it
  was stacked on, which is the commit the PR before it merged as (`stale_base.batch_tested`). A PR
  that was labelled and marked ready and then did not merge is converted to draft and back with no
  label, which starts a full run, so no later landing merges it on the skipped one. A member that
  fails a check, such as a moved head or a landing that left the line, does not merge, and neither
  does any member after it. The operator ruled on 2026-12-31 that the members are labelled
  together: a holder killed between those labels and the merges leaves members ready on a run that
  tested them only behind each other, and master's own run tests what lands.
- **A batch never fails a landing.** A batch that cannot be formed leaves the holder to land its
  own PR, and a failure while the members merge ends the batch and leaves the holder's deploy to
  go on. The members' merges come out of the two merge budgets `LAND_DEADLINE` already counts for
  the holder's own wait, up to ten minutes each. A member that no longer fits in what that wait
  left lands alone, so a batch asks no lander unit for a longer deadline.

### What a batch run proves

- **A labelled PR run asks the proof.** `prove` runs on a pull request that carries the
  `landing-batch` label, and `tested_tree.py prove-head` answers whether the head carries a
  tested-tree record. A member's own run then takes two short jobs. The label only decides whether
  `prove` takes a runner, so an unlabelled PR run pays nothing. The question does not compare
  trees: the tree a pull-request run checks out is the merge GitHub built at the PR's last push,
  and the batch tested a different one. The landing merges a head a batch tested only while master
  is still the commit the batch stacked it on, and master's run compares the tree again after.
- **The required checks beside the gate ask too.** `flux-deletion-drill` and
  `renovate config validator` each run once on the batch's tip, and the gate's record says nothing
  about them. Each starts with `.github/actions/batch-check`, which runs
  `tested_tree.py prove-check`: the record names the batch's run, that run names its tip, and the
  check passes on the member when it was green there. A check still running on the tip is waited
  for, and a red, skipped or missing one is run in full. The landing holds its turn through that
  wait.
- **The batch's gate records each member's tree.** On a PR from a `queue/` branch of this
  repository, the `pr_gates` job reads the member numbers from the PR's body, rebuilds each
  stacked tree from the run's base and the members' heads, and answers a tree for a head only when
  the last rebuilt tree is the tree the run tested (`tested_tree.py stack-batch`). The gate posts
  those records once every job has passed. The run takes pull-request numbers only, because anyone
  who can open a pull request could name a head and a tree of their choosing. A batch the run
  cannot rebuild is not red: its members land one at a time.
- **Only the last stacked tree is tested.** The record on an earlier member names a tree the run
  never checked out, so an earlier commit of a batch can be red by itself. The operator accepted
  this on 2026-11-13. `scripts/deploy_tools/await_ci.py` lets a descendant's verdict stand for a
  commit that has none.
- **A fork's head is never stacked.** A batch's run executes its members' code, and the gate posts
  what that code answered with a token that can write statuses. `stack-batch` refuses a batch that
  names a fork's head. That refusal is not the boundary: a pull-request run takes its workflow and
  its scripts from the merge it tests. The boundaries are who can push a `queue/` branch and the
  landing, which stacks no fork's head. The `agent branch fence` ruleset lets only the admin role
  and Renovate create a branch outside `worktree-claude+**`, so only a landing that can already
  merge to master can push a `queue/` branch.

### A red batch

The holder's own run splits a red batch in two: the holder's PR and its members
(`land_lib/batch.py:_settle`).

- When the batch's run is red or gives no verdict in 45 minutes, the holder forms no second batch
  and gets a run of its own PR, which it owes in any case. Until that run decides, each member's
  place reads `split`, which no holder stacks.
- When the holder's run is red, the red PR was the holder's. The holder clears each member's
  answer, so the next holder can stack them.
- When it is green, or the holder's landing ends another way, the holder writes `alone` into each
  member's place. A member's own landing reads it on its next poll, leaves the line, and waits for
  the turn as a ready PR does. When it takes the turn it forms no batch and gets its own run,
  which says whether it was the red one.
- A place that carries an answer is not listed as waiting. A place keeps its first answer other
  than `split`, so a later one cannot turn `merged` into `alone`. A member that takes the turn
  while its place reads `split`, because the holder stepped out of the turn for a rate-limit wait,
  lands alone.

The split never costs a run more than every member landing alone would.

### What shapes the batch

- Only the `prek` gate reports on a push to master. The other two required contexts report on a
  pull request alone, and both skip a draft, which reads as a pass. A draft member therefore lacks
  only the gate, and GitHub refuses to merge a draft, so the landing marks it ready and its run
  must pass the gate. Without the labelled proof that run is a full sweep.
- The render-diff and cluster-pin gates take the run's base as `HEAD^1`, so on a batch they judge
  the members together. Two rules can refuse a batch whose members each pass alone: the pin rule
  above, and the rule that refuses a new edge beside a change to its dependent. Such a batch is a
  red batch.
- A squash merge of each member keeps one commit a PR on master, with the PR marked merged.
  Merging the batch's own pull request would be one run and no member runs at all, and it was
  refused: a rebase merge leaves the members' PRs closed and unmerged, and a merge commit puts
  every commit of every member's branch on master.
- `promote` publishes a bundle for a commit only when its `images` job runs, and a newer pending
  `images` job evicts an older one. When a batch's commits reach master within a minute, the
  middle ones can get no bundle, and `decide` promotes the newest commit that has one, which is
  usually the batch's last. A landing of a middle commit already waits for a promotion of a later
  commit to cover it.

## No self-hosted runner and no paid plan

**The operator ruled on 2026-11-20 that CI gets no self-hosted runner and no paid GitHub plan**,
whose Pro tier allows 40 concurrent hosted jobs. The cap is therefore relieved only by taking
fewer slots.
[No Self-Hosted CI Runner](../../adr/0054-ci-gets-no-self-hosted-runner.md) is the record.

The question reopens on one of three changes. The heavy jobs of launcher-dispatched runs come to
hold more than about a third of the slots at the cap. The operator reopens the runner controller's
credential or paid capacity. The repository goes private, which is the question of
[CI Only on GitHub's Runners](../../adr/0018-the-repository-stays-public-and-ci-stays-hosted.md).

Three facts decided against runner pods on 2026-11-20:

- **Pods reach little of what holds the cap.** A launcher starts pods only for a run it
  dispatched, so pods would serve batch runs and master pushes alone.
- **A pod is slower than a hosted leg**, and wins only when the hosted wait is over about 100 s.
- **The hosts are loaded when the cap binds, and short of memory.** One run's heavy jobs need
  about 5 GiB under `kubepods`, outside the fleet's bound.

The test jobs stay able to run in a pod that has no root:

- `.github/actions/pytest-tools` puts SOPS, age, apt-utils and busybox in `~/.local/bin`, and
  refreshes stale apt lists into a directory under `$RUNNER_TEMP`. `hooks` unpacks Vale into
  `$RUNNER_TEMP/bin`.
- One use of root remains: `.github/actions/setup` installs `libyaml-dev` when it is missing, and
  adds the fallback apt mirror through `sudo -n`. A runner that refuses sudo keeps its list and
  prints a notice.
- The last step of `pytest-tools` fails a leg that lacks one of the binaries test modules skip
  without. `tests/repo/ci_workflows/test_ci_baseline_binaries.py` holds that step's list against
  every skip gate in the suite.
- `test_no_resourcequota_is_declared_outside_the_runner_namespace` refuses a ResourceQuota
  anywhere but `ci-runners`.

## Compare two versions of a step

A timing on a shared runner or a busy host moves by a third between two runs of the same code.
So compare on fixed inputs, and prefer a count or a replay of recorded runs to one stopwatch
reading.

| Step | Command | What is fixed |
|---|---|---|
| A CI run, a promotion | `ci_slot_cost.py --chain <run ids>` | The run ids. A finished run's job times never change. |
| The test suite | `pytest_shard.py --leg-spread <run id>` | The run id. Each leg's wall is divided by its runner's speed, which the module weights give. |
| The render | `homelab_render.py cluster --out <dir> --revision <sha>`, then `shadow_diff.py digest <dir>` | The tree and the revision. The two digests must be equal before the times are compared. |
| The commit hooks | `prek run --files <the same files>` | The file list. Run it once first, so both versions start with warm caches. |

To judge a change to a workflow, chain the runs before it and the runs after it. Read the family
that is `critical` in most of them: a cut to any other family leaves the wall time as it was.

A test that guards a speed-up counts work, never seconds, so it gives the same answer on every
machine.

## Why it works this way

- **2026-11-14:** the operator ruled that every landing forms a batch and that sessions and the
  fan-out open drafts. A branch's first run is red no more often than a later one, so a draft
  gives up little by having no run when it opens.
- **2026-11-15:** updating every stale ready PR inside the turn was refused, because each update
  holds the turn for a whole run. A landing on the host was not trusted to test a stacked tree,
  because a sweep on daniel-box read green for trees a runner failed: its locale, its tools and
  its files differ.
- **2026-11-20:** 1.38 full runs ran per merge, against an estimate of 0.3 to 0.4 for batches of
  four. Most of the extra was held fan-out PRs marked ready too early, so a held PR stays a draft.
  Count full runs, not runs with more than two jobs: a member's proof run has three jobs.

## See also

- [Landing a Pull Request](../landing/landing.md) holds the turn, the line and the batch as built.
- [Self-hosted runner spike](../../archive/self-hosted-runner-spike.md) holds the 2026-09-22
  measurements behind [CI Only on GitHub's Runners](../../adr/0018-the-repository-stays-public-and-ci-stays-hosted.md).
