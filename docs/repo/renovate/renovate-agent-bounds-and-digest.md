# `renovate-agent` — what bounds a run, and what its digest measures

Working-out moved off `hosts/components/renovate-agent/CLAUDE.md` (#2995), which a session
reads on every touch of the unattended agent. The role doc keeps the arming procedure and the
autonomous-role contract; this page keeps the modules `files/` ships, the lander, the session's
own identity and the arming checklist, the four bounds and why each is the var it is, where the
session works, what the Discord digest measures, and the exit codes behind the alive verdict. `docs/repo/renovate/renovate-notify-internals.md` is the sibling page for the reporting half.

## The modules `files/` ships

- `agent_logic.py` — the pure half: the run gate, the before/after delta, the digest text.
- `agent_toolbox.py` — `AgentTools`, the four process boundaries a test replaces. It names
  the other two modules nowhere, which is what makes it the leaf they both import.
- `renovate_session.py` — the session unit's script: it runs the headless session and writes
  what it printed into the exchange.
- `renovate_agent.py` — the entry module: config, the `gh` census, the session, the digest,
  the crash report.
- `branch_rebuild.py` — the tick of Renovate's rebase box, and the wait for a rebuilt head that the
  lander may try. *A stale base is retried once* below says when the runner uses it.
- `ready_gate.py` — whether the hourly timer may start a run. *The hourly check* below has its rules.
- `checkout_wait.py` — the wait for the primary checkout to carry master's landing code. *Stale
  landing code is retried once* below says when the runner uses it.
- `land_renovate_pr.py` — the lander, run by `renovate-agent-land@<n>.service` rather than by
  the session. *The lander* below says why it is separate.
- `renovate_floor.py` — the floor the lander reads: the paths that need the operator's approval, the
  digest-only and routine exceptions, the branch-pusher check and the soak-status check.
- `renovate_identity.py`, which the `host-lib` component installs from `hosts/lib/` — Renovate's two GitHub logins,
  `app/renovate` and `renovate[bot]`. The census, the author check in `land_renovate_pr.py`
  and both floor checks read them there, as `hosts/components/renovate-notify/` does.
- `ci_verdict.py`, which the `host-lib` component installs from `hosts/lib/` — `CommitStatus`, the parsed commit status the
  lander hands the soak-status check, and `ci_verdict`, which grades a rebuilt head's CI.

`component.yml` names each module in `files:`. The list is not derived from the directory, so a
module in `files/` and not on the list is one the host never receives.
ENFORCED:
`hosts/tests/repo_crons/test_renovate_agent_modules_are_shipped.py::test_every_shipped_module_is_installed`.

## The hourly check

`homelab-renovate-agent-ready.timer` starts the same service as the daily timer, at 40 minutes past
each hour. The service's `ExecCondition=` then runs `files/ready_gate.py`, before the root setup
and before any Claude session. Exit 0 lets the run start. Exit 1 skips it, which systemd does not
count as a failure. Exit 255 is a crash, which fails the unit and pages. The daily timer and a start by hand
skip the check.

A PR counts as ready when the lander would take it with no further act by a person:

- `land_renovate_pr.refusals` finds nothing, and `approval_reasons` finds nothing or the operator
  approved the head.
- The CI gate passed on the head, and the soak status, where there is one, passed.
- Renovate does not merge it itself, which the PR body says, and its title carries no `(manual`.

The check then starts a run when a PR became ready since the last run started, and none has in the
last 60 minutes. The quiet hour gathers the PRs one Renovate night opens into one run. It compares
with the start of the last run, so a PR a run left open does not start the next one: the daily
run looks at it again. A new head or a fresh approval makes a PR ready again.

`homelab_deploy_hold_active` and `homelab_deploy_reboot_window_active` must both read 0 in
Prometheus. The check also starts nothing in the 8 hours before the weekly reboot. That window opens
5 hours 25 minutes before the reboot, and a run with landings can take an hour, so a later start
could still be waiting when the host goes down. The cap, 2 starts in 24 hours, is counted in `ready-starts.json` in the controller's
home, which the check writes before the run starts. A run that dies early is therefore not started
again an hour later.

A quiet hour costs one `gh pr list`, and one to eight more reads for each open Renovate PR.

*A month replayed.* Over the 32 PRs the agent could have landed between 2026-11-25 and 2026-12-25,
the daily run alone gave a median wait of 9.8 hours from ready to picked up. With the hourly check it
was 1.4 hours, for 23 more runs. The cap allows 60 in a month.

## The lander

`renovate-agent-land@<n>.service` lands one Renovate PR for the agent. It runs
`files/land_renovate_pr.py` as the operator's user, because `land.sh` deploys. The
controller user, `renovate-agent-ctl`, may start it through
`templates/50-renovate-agent-land.rules.j2`, and the session's user may not. The runner starts
it and then reads `/var/lib/renovate-agent-land/<n>.verdict`.

The lander re-reads the PR from GitHub with the operator's token and lands it only when every
check in its module docstring passes. The denied roles come from
`uv run --frozen python scripts/dev/k8s_autodeploy_counts.py --denylist`, run in
`RENOVATE_AGENT_REPO_DIR`, the checkout from which it runs `land.sh`, so `renovate.json`'s rule
and the lander read one derivation. A non-zero exit, a timeout or output holding no list refuses
the landing. It never reads the PR title, because the session can edit a title. ENFORCED:
`hosts/components/renovate-agent/tests/test_land_renovate_pr.py`, which also holds the polkit
rule's unit-name pattern to the PR numbers the script accepts.

**The floor decides which landings need the operator's approval** (dotfiles#967 slice 1).
`files/t2-approval-floor`, installed at `/usr/lib/homelab/t2-approval-floor`, is the one list
every T2 lander reads (A5a). A lander that sets `LAND_APPROVAL_PATHS` to it reads it through
`land_lib/policy.py`, and a test holds the two matchers equal over every tracked path. A
missing or empty file refuses the landing. `homelab-claude-land@`, the T1 lander for the
phone host's sessions, keeps its own narrower list. The floor lists the paths a session, a host package or the landing itself runs:
`hosts/`, the secrets, the interpreter pins, `.github/`, `.claude/`, `scripts/`, every
`conftest.py` and `CLAUDE.md`, and each role's `tests/` and `files/`. A plain entry is a path
prefix, and an entry holding `*` is a glob over the whole path. A PR changing a floor path
needs approval, unless the change is a digest-only bump: a modified host component
`defaults/main.yml` whose every changed line is an `*_image:` line that differs only in its
`@sha256:` digest. A PR also needs no approval for a routine change, described next. It does need
approval when anyone but `renovate[bot]` pushed to its
branch since the branch's newest creation, as the repository activity API reports it. The
lander refuses outright a `renovate/stability-days` status that `renovate[bot]` did not post,
because DanielClaudeBot's write access can post a status.

**A routine change lands without approval** (operator ruling 2026-12-22). `Routine` in
`files/renovate_floor.py` judges it on the files at the PR's merge base and head:

- **Python development tools.** The lander parses `uv.lock` and `pyproject.toml` on both sides.
  Each package entry that is new or differs must come from PyPI and hold only files uploaded at
  least 7 days earlier. In `pyproject.toml` only the version of an exact pin in a dependency
  group may differ.
- **homelab-mcp's base image.** Only the digest of its `FROM python:` line may differ, and the head
  must carry Renovate's own passed `renovate/stability-days` status. An absent status refuses.

A package that `[project] dependencies` pull in is never routine. `promote.yml` runs those packages
beside `PROMOTE_TOKEN`, they write every cluster manifest and host package, and `bootstrap-host.sh`
runs them as root. The builder renders host packages with `--no-default-groups`, so no
development tool reaches a package that root installs. A development tool does run as the
operator's user, in every session's test run and in the primary checkout's venv.

`exclude-newer` in `pyproject.toml` and the `pep621` rule in `renovate.json` hold Renovate to the
same 7 days, so its PRs arrive old enough to land. A security fix younger than that fails to lock
until someone adds an `exclude-newer-package` entry, and that PR needs approval. Everything else on
the floor still needs it, and a refusal's digest line says why, such as `ruff 0.17.8 is too new until
2026-12-26`.

The lander then runs `land.sh` with `LAND_REQUIRE_HEAD` set to the head it checked, and adds
`LAND_REQUIRE_APPROVAL` and `LAND_APPROVER` when the floor flagged the PR. land.sh refuses a
head that moved and, when asked, a head the operator has not approved. The test
`test_every_top_level_entry_is_on_the_floor_or_classified` in
`hosts/components/renovate-agent/tests/test_renovate_floor.py` fails when a new top-level entry
is neither on the floor nor listed with a reason.

A refusal before any merge exits 3, `REFUSED_EXIT` in `files/land_renovate_pr.py`, and the unit
lists 3 in `SuccessExitStatus=`. A pre-merge refusal is an expected end, so it leaves the unit
inactive and `SystemdUnitsFailed` quiet (#8729). Its verdict line starts with `REFUSED: `. Two kinds
count: a failed check in the lander itself, and a land.sh `VERDICT: refused` on a PR that
GitHub's REST API reports unmerged. For the second, the lander writes the marker in front of
land.sh's own line. land.sh merges the PR itself, so nothing merges it after land.sh exits. A failed
REST read keeps land.sh's line and exit 1, because a refusal can also come after the merge. A land.sh
crash prints `VERDICT: refused` too, then its traceback. The traceback keeps the line and exit 1, so
a broken deployer still fails the unit. Any other land.sh failure keeps its own nonzero exit and
fails the unit.

**The session nominates and the runner lands** (#967's I9, guardrails plan B2r). The session
writes a `land` request for each PR it would land, and lands nothing itself. After the session
ends and the other requests are carried out, `files/run_requests.py` starts the lander for each
nomination in file order, one at a time, with a plain `systemctl start` that blocks until the
landing ends. It goes on after `VERDICT: settled`, `VERDICT: nothing-to-deploy` or a refusal
before any merge, and starts no further landing after anything else. The `REFUSED: ` marker names
that refusal, because land.sh prints `VERDICT: refused` for a PR that did merge too. The runner never
reads the exit status for it: systemd unloads a unit that ended in success, and a later `systemctl
show` reports status 0. It lands at most
`renovate_agent_max_prs`, skips a PR the run closed, and starts nothing once
`renovate_agent_run_timeout_s`, the deadline for the session and the landings together, has
passed. A wait cut short by that deadline leaves the landing running in its own unit. The
digest names each nomination the runner did not land, with why, and each PR that landed on a retry.

**A stale base is retried once** (#13390, operator ruling 2026-12-24). land.sh refuses a head when
master changed one of the PR's files since the run that tested it. Beside `LAND_REQUIRE_HEAD` it
gives that refusal the cause `head-stale`, and the lander then starts its line with
`REFUSED: stale base at <head>: `. On that line alone, the runner does this before the next
nomination (`files/branch_rebuild.py`):

1. It ticks Renovate's rebase box with `scripts/dev/renovate_rebase.py`. A script that refuses, such
   as for a PR in its waiting period, ends the retry.
1. It reads the PR every minute until the head has changed and the CI gate has passed there. The wait
   ends after an hour, at the run's deadline, on red CI, or when the PR is no longer open.
1. It ends the retry when the rebuild lost the refused head's `renovate/stability-days` status, when
   the new head's status is not one that `renovate[bot]` posted as passed, or when the new head
   changes other lines than the refused head did.
1. It starts `renovate-agent-land@<n>` a second time. That is a fresh lander, so the stability
   status, the approval floor, the pusher check, the denylist and `DEPLOY_HOLD` are all judged on
   the new head, which the lander then pins.

A second stale base ends the PR's run. An answer from GitHub that cannot be read is read again until the wait ends,
and then counts as refused. A retry that starts no second landing merged nothing, so the run goes on
to the next nomination. A second landing is graded like a first one. The retry uses none of the run's
landing cap. A `refresh` request for the same PR is skipped.

*Why Renovate's box and not GitHub's update-branch call.* An update pushed by our account breaks
three things, measured on this repo's PRs on 2026-12-24:

- The activity API names `DanielH2018` as the pusher, so the floor asks for the operator's approval.
- The merge commit carries no `renovate/stability-days` status. All 6 heads that had a passed one
  lost it.
- Renovate posts an "Edited/Blocked Notification" and stops rebasing the branch.

After a tick `renovate[bot]` pushes the new head itself. In 4 of its rebuilds the old head had a
passed status, and all 4 new heads had one too. Over 29 ticks from 2026-11-08 to 2026-12-19 the push
came 75 to 678 seconds after the tick. The slowest of 38 successful pull request CI runs took 473
seconds, so an hour covers both.

*A PR that never had a soak status may land on its retry* (operator ruling 2026-12-24), as it may on
a first landing. Renovate posts none for an update no `minimumReleaseAge` rule matches, such as an
lscr.io `FROM` line: 27 of the last 60 merged Renovate PRs carried none on 2026-12-24. A PR that
had the status and lost it in the rebuild is refused.

*A passed soak status does not always mean a wait.* A k8s `*_image` pin from GHCR or lscr.io has no
release date, and `timestamp-optional` makes Renovate post a passed status for it at once. homepage
v2.10.0 opened 11 minutes after its release (#11823) with that status.

*A rebuild that changes the update is left for the next session.* Renovate looks its versions up
again when it rebuilds, and the session read the release notes of the versions it nominated. So the
runner compares the lines that each head removes and adds, file by file, against its merge base with
master. Only their position may differ. A file GitHub sends no patch for, which a large change is,
counts as different. The digest then says the rebuilt head `is not the update the session nominated`.

*The runner's reads need no commit-status permission.* Its token has none. It reads the CI gate, the
statuses and the two compares over REST, and GitHub documents each as usable "without authentication
or the aforementioned permissions if only public resources are requested." This repo is public.
`renovate_rebase.py` reads the soak status the same way. If the repo turned private, those reads
would fail and every retry would end refused.

*A head the operator approved is never retried for a stale base.* land.sh gives that refusal no
cause, because a new head needs a new approval.

**Stale landing code is retried once** (operator ruling 2026-12-24). land.sh refuses to merge from a
checkout whose landing code is older than master's, and the lander unit runs it from the primary
checkout, so a merge that changes landing code minutes before the run stops every landing. land.sh
gives that refusal the cause `checkout-behind`, and the lander then starts its line with
`REFUSED: landing code behind <commit> at <head>: `. `<commit>` is the newest master commit that
changed landing code, which land.sh prints as `needs`. The sync stops at the newest green commit, so
a red or pending commit on top of `<commit>` does not hold the retry back. On that line alone, the runner does this before the next nomination
(`files/checkout_wait.py`):

1. It reads the PR every minute. A PR that closed, or whose head is not `<head>`, ends the retry at
   once, because no session assessed the new head. The next PR keeps the time not spent.
1. In the same step it reads `homelab_checkout_head_info{sha}` in `checkout_sync.prom`, until that
   commit is `<commit>` or a descendant of it. `homelab-checkout-sync` writes the file at the end
   of each run, every 10 minutes. The runner's user cannot read the checkout itself, and it never
   starts the sync.
1. It starts `renovate-agent-land@<n>` again, which repeats every check.

The waits of one run share 30 minutes, and none passes the run's deadline. That covers master CI and
two sync runs. Once the checkout has caught up, the next PR refused for this cause starts at once.
When the 30 minutes are spent, the next PR's checkout is read once and not waited for. The digest then says
where the checkout is, which commit it lacks, and the reason the sync refused, such as
`dirty` for an untracked file.

*A PR may meet both refusals in one run, in either order.* It gets one retry for each cause, so its
landing starts at most three times. A second refusal for a cause already retried ends the PR's run,
and the digest names every cause the runner retried.

**Refreshes follow the landings.** A landing can leave the next PR's branch out of date, above all
for `uv.lock`. The session then writes a `refresh` request, and the runner runs
`scripts/dev/renovate_rebase.py` in its clone, with the clone's own venv. The script ticks
Renovate's rebase box, and refuses with exit 3 while the PR is in its waiting period, which the
runner logs as not done. The runner skips a PR it closed or may have merged, and starts no refresh
past the run's deadline. Nothing waits for the refresh, so the PR lands on a later day.

**A stopped session lands nothing.** The operator ruled on 2026-12-23 that a session killed partway
gets none of its remaining landings, because it may have stopped in the middle of checking a PR.
The time limit, the spend limit and a kill all count. So does a session that ended in an error,
which leaves a check half done in the same way. The runner logs each landing as
`not done: the session was stopped`, and the digest names it. It starts no refresh either. A close,
a comment or a re-run is still carried out.

**The session runs in its own unit** (guardrails plan B2r-2a). The runner starts
`homelab-renovate-agent-session.service`, which polkit lets only the controller start
(`templates/50-renovate-agent-session.rules.j2`), and waits for it through
`hosts/lib/host_lib.py:start_unit`, the helper the landings use too. The unit runs
`files/renovate_session.py`, which runs the headless session in the controller's clone.
Its `TimeoutStartSec` is `renovate_agent_session_timeout_s`, so systemd stops a session at its
wall clock and the runner reads `Result=timeout`. The script captures the session's output and
writes it to `session.out` under the exchange directory's `out/`, so session text never reaches
the journal. The runner's journal
line for each request carries fixed words only, for the same reason (#8676).

**Two users** (dotfiles#967's I1, guardrails plan B2r-2b). `templates/renovate-agent-pins.j2`
pins both, so no inventory value moves either:

- `renovate-agent` (uid 901) runs the session. It holds the read-only GitHub token and the
  Claude credential, from `/etc/renovate-agent/session.env`, and reads its settings from
  `/usr/lib/homelab/renovate-agent/session.conf`, which carries no secret.
- `renovate-agent-ctl` (uid 905) runs the runner. It holds the write token, from
  `/etc/renovate-agent/ctl.env`, reads `config.env` with the Discord webhook, and keeps the run
  record in its home, `/var/lib/renovate-agent-ctl`. Only it may start the session and lander
  units.

The two meet in `/var/lib/renovate-agent-exchange`, which the controller owns with the session
user's group, mode 2750. The runner recreates `requests/` and `out/` inside it on each run,
group-writable and set-group-ID, so the session can write there but cannot replace either
directory. The runner reads each file there without following a link, and treats a link or a
non-regular file as no output. The controller runs with the session user as a supplementary
group so it can read what the session wrote.

This runner and triage's `claude_triage_run.py` stay separate modules (decided 2026-11-14).
They share only the call that starts a session, and even that differs: the flags, how each
hands the session its token, and how each reads the output. What they do share lives in
`hosts/lib/host_lib.py`: `start_unit`, `fresh_dir` and `read_untrusted`. The runner reads the
session's result with a 1 MiB cap, `SESSION_OUTPUT_MAX` in `files/renovate_agent.py`, because a
long closing summary can pass the 16 KiB a request file gets.

The lander unit's `ExecStartPre` replaces the last run's line with a `VERDICT: none` line before
the lock wait, and the script writes `PENDING` once it holds the lock. A unit that systemd stops
mid-landing, by `TimeoutStartSec` or a kill, leaves `PENDING` behind. The runner therefore reads
the unit's `Result` first: only `success` and `exit-code` mean the script wrote its outcome, and
anything else is no verdict (#5205).

## The session's own identity

The session reads third-party text: release notes, changelogs and PR bodies. It runs as
`renovate-agent` so that text steering it reaches nothing able to change `master`.

- **Home, toolchain and clone.** `renovate_agent_home` (`/var/lib/renovate-agent`) is the
  session's home, a tmpfs the session unit mounts for each run (guardrails plan B2-3b). The
  directory on disk is a root-owned, empty mountpoint, which the setup clears. Everything the
  session runs or reads comes
  from the controller instead, pinned in `templates/renovate-agent-pins.j2`:
  `/var/lib/renovate-agent-tools` holds the operator's `uv`, `uvx`, `prek`, `claude_guard`,
  `claude_worktree` and hooks, the pinned Python and Claude Code, and
  `/var/lib/renovate-agent-clone` is the clone at `origin/master` the session works in. The
  controller owns both, and the session reads them through its group and cannot write them, so
  a session cannot change its own guard or leave a file for the next run. `renovate-agent-setup`
  refreshes both as the controller before each run, only while no run holds the lock, then
  regroups them as root with `chgrp -R -h`, which follows no link. The session unit names the
  clone safe through `GIT_CONFIG_*`, because git refuses a repository another user owns. The
  run record is in the controller's home, which carries the set-group-ID bit and group
  `sys_user`, so the docs cron reads it.
- **Settings.** The session passes the root-owned
  `/var/lib/homelab-claude-config/current/renovate.json` with `--settings`, which
  `homelab-claude-config-render` publishes from the verified dotfiles tag. Its three hook
  commands run the controller's copies under `/var/lib/renovate-agent-tools/.claude/hooks`. The
  setup removes any settings or hooks copy from the session's home, and `claude-guardrail-ack` posts
  one that comes back.
- **Project hooks.** `.claude/hooks/run-hook.sh` defaults to the operator's checkout and uv. The
  unit sets `RUN_HOOK_PROJECT_DIR` to the clone, `RUN_HOOK_UV` to the controller's uv and
  `UV_NO_SYNC=1`, and the setup runs `uv sync --frozen` in the clone before each run, so a hook
  never writes the venv. A guard that cannot import its dependencies raises, and the dispatcher
  drops its verdict without a word. `block-footguns` also needs the `claude_guard` package,
  which the dotfiles repo deploys only under the operator's home; without it the guard asks on
  every command naming `gh`. The unit's `CLAUDE_GUARD_HOME` points both the dotfiles hooks and
  the repo's at the controller's copy.
- **GitHub tokens.** Two fine-grained tokens for this repo alone (guardrails plan B1).
  `renovate_agent_gh_token` is the runner's: pull requests and actions read-write, contents,
  checks and metadata read, in `ctl.env`. `renovate_agent_gh_read_token` is the session's,
  with no write permission at all, in `session.env`. The session asks for a close, a comment,
  a re-run or a refresh by writing a JSON request into `/var/lib/renovate-agent-exchange/requests/`,
  which `renovate_session.py` passes to Claude Code with `--add-dir` so a headless Write there
  needs no approval. The runner carries each request out with its own token
  after the session ends, through `files/run_requests.py`, and logs each outcome to
  `requests.jsonl` in the state directory. A landing's line carries `retried`, the list of causes the
  runner retried, and its `detail` says how the last retry ended. A request must be a regular file under 16 KiB,
  opened without following a link and without blocking, and must name an open Renovate PR the
  run counted. Anything else is refused and logged. The lander merges with the operator's
  token.
- **Claude credential.** `renovate_agent_claude_oauth_token`, from `claude setup-token`. It
  and the read token reach the session as environment variables through
  `/etc/renovate-agent/session.env` (root 0600), which systemd reads as root.
- **Confinement.** `ProtectHome=yes`, `ProtectProc=invisible`, `NoNewPrivileges=yes` and
  `PrivateTmp=yes`. A same-uid sandbox was ruled out first: systemd 255 has no `PrivatePIDs=`,
  so a session running as the operator could read the operator's other processes and user bus.
- **Its config is read-only to it.** `session.conf` is a root-owned packaged file, and
  `config.env` is readable only by root and the controller. A steered session could otherwise
  raise its budget or point `PROMPT_FILE` at a prompt of its own for the next run.
- **The run lock is in the controller's home.** `fs.protected_regular=2` refuses an `O_CREAT`
  open of another user's file in sticky `/run/lock`, and the old lock there belongs to the
  operator.
- **Deploy holds.** The wrapper reads no hold. The session's token cannot read the `DEPLOY_HOLD`
  variable, so its prompt reads `homelab_deploy_hold_active` from Prometheus. `land.sh`, run by the lander as the operator,
  refuses a landing under `DEPLOY_HOLD`.

ENFORCED: `hosts/tests/repo_crons/test_renovate_agent_identity.py`, which also runs the prompt's
`systemctl` commands through the repo's own PreToolUse:Bash dispatcher.

## Arming it

The host package's render fails while no file holds one of the credentials. To arm the agent:

1. Create a fine-grained token for the repo with exactly the permissions above.
2. Run `claude setup-token`.
3. Store the first with `secret.py set renovate_agent_gh_token` and the second with
   `secret.py set renovate_agent_claude_oauth_token`. Commit both files, then run
   `secret_rotation.py sync`.
4. Set `renovate_agent_enabled: true` in `hosts/daniel-box/vars.yml`, and let the next
   package version arm the timer.
5. Start one run by hand and watch it. Auto mode's classifier decides whether the session may
   write its request files, and nothing short of a real run tests that.

## Exercising the wrapper without arming anything

`RENOVATE_AGENT_CONFIG` overrides the config path, so the I/O shell can run end-to-end against a
throwaway config before the timer exists. Point `REPO` at the real repo with the backlog empty and
the gate returns before it spends a session, which makes it a free pass through config parsing,
the `gh` census and the return path:

```bash
RENOVATE_AGENT_CONFIG=/tmp/agent-test.env \
  PYTHONPATH=hosts/lib \
  uv run python hosts/components/renovate-agent/files/renovate_agent.py
```

The `PYTHONPATH` stands in for the host's modules. The `host-lib` component
installs `host_lib.py`, `ci_verdict.py`, `renovate_identity.py` and `claude_config_lock.py` in
`/usr/lib/homelab/`, which the script appends to `sys.path`. A run from the repo
cannot import any of them without the `PYTHONPATH`.

The override exists for exactly this. Without it the first armed tick would be the first time this
code ever ran.

## What bounds the run

The user boundary above bounds what a run can reach. These vars in `defaults/main.yml` bound
what it costs:

--8<-- "assets/generated/fragments/pr-agent-bounds.md"

Why each bound is the var it is:

- **`renovate_agent_max_prs`:** each landing is a CI wait plus a tick plus a deploy plus a
  health gate. The cap fits the wall clock, and the rest wait for a later run.
- **`renovate_agent_run_timeout_s`:** the wrapper's own kill, which still posts a digest naming
  the timeout.
- **`renovate_agent_unit_timeout`:** systemd's backstop. It kills the whole cgroup and posts
  only the `OnFailure` alert, so it must never trip first.
- **`renovate_agent_budget_usd`:** a runaway backstop, not a planned stop. See below.

**The budget must not be the binding constraint.** The PR cap is what bounds a normal run; the
budget only catches a loop. A session stopped at either limit loses its landings for the day.

**The session never runs in the primary checkout.** One untracked file in `/home/<user>/server`
parks `homelab-checkout-sync` silently. The session works in the controller's clone, which it
cannot write, so it leaves nothing behind in any checkout. Its token has no contents write, so
it has nothing to commit anyway: a `manual —` work order ends as a hand-off in the digest. The
lander runs `land.sh` in the primary checkout as the operator.

## The digest measures effect, not completion

`is_error: false` plus `terminal_reason: completed` means the process ended cleanly, not that any
PR moved — a session that achieved nothing still writes a confident closing paragraph. So the
wrapper censuses the open PRs authored by `app/renovate` **before and after**, and the digest's
headline is that delta:

- `resolved #a, #b` — those PR numbers left the open set and GitHub reports them `MERGED`.
- `ran and merged no Renovate PR` — PRs left the open set, but none merged. Each one is listed as
  `closed without merging` or `state unreadable`.
- `ran and no Renovate PR changed state` — the failure that would otherwise read green.
- `ran on <host>, and what moved is unknown` — the second census failed, for example on a rate
  limit. The digest then says the open PRs could not be read, and names what the run landed.
- `FAILED — <reason>` — timeout, non-zero exit, or `is_error`.

**The digest is up to four Discord messages.** The first holds what the wrapper measured. The
session's summary follows as quotes, split between lines, in at most three messages of 1,850
characters. A longer summary ends in `…(truncated)`. Four messages are what one flush of the
unsent-message queue posts. A zero-width space after each `@` keeps the summary from pinging
anybody.

The operator ruled on 2026-11-14 that an unattended session keeps its transcript and loses
in-place resume, so the digest prints no resume command. Its cost line names the transcript
instead: once `claude` exits, on its own or at the wall clock, the session script copies the
transcript from the tmpfs home into the exchange's `out/`, cut at 32 MiB, and the runner keeps
it as `<STATE_DIR>/transcripts/<run time>.jsonl`. The newest 30 stay. Then the runner deletes
`out/` and `requests/`, so nothing the session wrote reaches the next run.

**What the session may write** (dotfiles#967's I2 and I8). `ProtectSystem=strict` makes every
path read-only but four tmpfs mounts and the exchange's `requests/` and `out/`. The home and
`/tmp` are 512 MiB each, `/var/tmp` and `/dev/shm` 64 MiB, and the unit's `MemoryMax` of 4 GiB
holds them with room to spare, so a full mount fails with ENOSPC rather than an OOM kill. The
unit also sets `TasksMax`, `MemorySwapMax=0` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.
`templates/renovate-agent-pins.j2` pins every size and cap.
`hosts/tests/host_config/test_unattended_session_bounds.py` holds both unattended session units to these
bounds.

Leaving the open set is not landing. A session can close a Renovate PR without merging it,
for one it judges superseded or dropped (#2746). So the wrapper runs `gh pr view <n> --json
state` for every PR that left the open set, and only a `MERGED` one counts as resolved (#2755). A
failed lookup lands in `state unreadable`, never in `resolved`.

The session opens no PR of its own. Its token has no contents write, so a `manual —` work order
ends as a line in the session's summary for a person to finish (#3420). The census therefore
reads only PRs authored by `app/renovate`. A census of the session account's own PRs, which
counted the superseding PRs earlier sessions opened, was retired with that change (#3421).

**The census filters the author locally, never with `gh pr list --author`** (#2772). With
`--author`, gh runs a GraphQL `search(` query, and GitHub's search index is eventually consistent.
The after-census runs seconds after the session exits, so the index can still list a Renovate PR
just merged as open. Without the flag, gh reads `repository.pullRequests`, which is current.
`_open_pr_listing` in `files/renovate_agent.py` is the listing the census reads, and
`test_agent_logic.py::TestOpenPrs` refuses the flag.

`permission denials:` on a digest line is the one to act on. Headless auto mode approving the
session's writes is the assumption the whole design rests on; it was measured against Claude Code
2.1.258 (a bash file create, a `sed -i`, and an `Edit` tool call all landed with
`permission_denials: []`), but a Claude Code upgrade can change it, and the failure mode is a
session that reads green and does nothing.

## The run record

Every tick appends one JSON line to `runs.jsonl` in `STATE_DIR` (`/var/lib/renovate-agent-ctl`), so
whether the agent is worth its cost is a count over one file rather than a read of 30 digests
(#2864). `run_record` in `files/agent_logic.py` builds the line, and each exit path writes one:

- `skipped` — the gate spent no session. `reason` says why, including the quiet empty-backlog
  skip that posts nothing to Discord.
- `ran` or `failed` — a session ran. The line carries `merged`, `closed`, `unread`,
  `left_open`, `touched` and `opened` from the measured delta, plus `cost_usd`, `turns` and the
  denial count, and `session_id` when the result JSON carried one (#4603). `landed` is the PRs the
  run's own lander landed; `merged` also counts one that anybody else merged meanwhile. Lines written
  before #3421 also carry `handed_off`, which no reader uses. When the open PRs could not be read
  after the run, the six measured fields are absent, `reason` says so, and `landed` is still there.
- `crashed` — the wrapper threw. `report_crash` writes this line before its Discord post.

The PR fields come from the census, not from the session's summary. `left_open` is the PRs
still open after the run, whether the session skipped them for the `k8s_autodeploy: false`
denylist, for the PR cap, or after triaging them.

`touched` is the subset of `left_open` whose `updatedAt` moved between the before-census and
the after-census, and it is the only field a comment-only triage reaches (#3032): commenting
on or labelling a PR moves it out of no set. **Read it as evidence, not as proof.** A Renovate
rebase during the run moves `updatedAt` too, and so does a refresh the runner asked for, or anyone
else who touches the PR meanwhile. A PR whose `updatedAt` either census could not read counts as
untouched, because an unreadable timestamp is no evidence. The digest names the same PRs on a
`left open but updated during the run` line.

A 30-day count:

```bash
jq -s --argjson since "$(date -d '-30 days' +%s)" '[.[] | select(.ts >= $since)]
  | {ticks: length, sessions: map(select(.result == "ran" or .result == "failed")) | length,
     merged: map(.merged // [] | length) | add, closed: map(.closed // [] | length) | add,
     touched: map(.touched // [] | length) | add, cost_usd: map(.cost_usd // 0) | add}' \
  /var/lib/renovate-agent-ctl/runs.jsonl
```

The file gains one line a day and is never rotated.

**An agent that lands nothing pages.** Each session writes `homelab_renovate_agent_unlanded_sessions`,
the newest sessions in a row whose `landed` is empty, and the unit's `ExecStopPost` publishes it.
`RenovateAgentLandsNothing` fires at 14, two weeks of daily sessions, and stays quiet while the agent
is disarmed. A skipped tick neither counts nor ends the row.

## The alive verdict

The unit's `ExecStartPost` writes the `renovate-agent` textfile verdict that
`RenovateAgentNotReporting` reads (`other-setup-checks.yaml`). It runs only when the wrapper
exited 0, so the rule reports silence and the `OnFailure` alert reports failure. M6 batch B4's
Cutover-1a deleted the `Renovate Agent — Alive` Kuma tile and the unit's beat to it, and B4's
token PR retired its push token a week later.

**The quiet skip exits 0**, because no open PRs is the healthy steady state.
`test_agent_logic.py::TestSkipExitCodes` pins it.

**A crash records its own reason** (`report_crash`, called from the `__main__` guard). Silence
plus an `OnFailure` page was not enough: the rule fired 28 hours later by deadman expiry with no
reason attached, which is what a host that is simply off looks like. For two days from 2026-09-08
that hid a one-line `prepare_worktree` failure, a directory at the run worktree's path that
`git worktree list` had no record of (#1477). The report writes a `crashed` line to the runs file
and posts the exception text to Discord. The deadman stays as the backstop for a host that is
genuinely off. The report is best effort and never re-raises, so a failed report cannot replace the
traceback that says what broke. ENFORCED:
`hosts/components/renovate-agent/tests/test_crash_report.py::test_a_crash_posts_the_exception_text_to_discord_and_the_runs_file`.

**The unit and `config.env` carry no Kuma push.** ENFORCED: the
`nothing-shipped-pushes-to-uptime-kuma` row of `tests/repo/census_rows/test_census_rows_text.py`.

The verdict's deadline is 28h, not the 25h the other daily checks use, because the verdict lands
at the end of the run: a fast run followed by one that draws the full jitter and runs to the
100-minute unit timeout spaces two verdicts 25h50m apart. `test_renovate_agent_unit.py` pins the
deadline between that gap and two periods, and `test_rule_deadline_literals.py` pins the rule's literal
to it.

## The denylist marker's own history

The session never touches a PR whose title or branch carries `k8s_autodeploy: false`. Two rules
keep that marker reachable:

- **Read the branch as well as the title** (#2641). Renovate titles a single-dependency group
  `Update <dep> …` and drops the group name, so the marker can survive in the branch alone,
  slugified as `k8s_autodeploy-false`. The prompt therefore reads `headRefName` beside the title,
  and `test_the_prompt_leaves_a_denylisted_pr_to_a_person` pins both tells.
- **Every rule carrying the marker sets `groupSingleUpdates: true`**, which applies the group's
  `commitMessageTopic` to a one-dependency branch too and so puts the marker in its title.
  `tests/deploy/test_renovate_denylist_marker_reaches_the_pr_title.py` holds it.
