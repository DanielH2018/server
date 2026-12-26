# `hosts/components/claude-code` — Claude Code's host half (daniel-server and daniel-box)

## Rules for editing this component, each with the section that holds its reason

- Never name a fleet unit's or user manager's drop-in `50-homelab.conf`: its change restarts the manager and ends sessions (*The fleet bound*).
- Pin the lander's, triage's and the restart broker's settings in their `-pins.j2` files; those and `component.yml` are on the lander's approval list (*The host packages own it*).
- Pass `--spawn=`, name `/usr/local/bin` in `PATH`, set `MemoryMax` on `user.slice` alone, never set swap max 0, and keep the pytest worker cap equal to chezmoi's `settings.json` (*Unit traps*).
- Stop any hand-run Remote Control host before a deploy; a restart that applies a `Slice=` change drops its sessions (*Activating it*).
- Take a toggle's subject back through the package, never an apply; a disarming PR deletes its `NotReporting` rule (*Monitoring*).
- Change a timer's schedule or deadline in its entry under `checks:` in `component.yml`, never in the timer or the script (*Monitoring*).
- Root writes nothing in the agent's home that the agent could replace with a link (*The host packages own it*).
- Keep the comment-only `zprofile` block declared (*The fleet bound*).
- Each unattended unit's rules are its own *Autonomous-role contract* section below. The main rule of each:
  - `claude-guardrail-audit`: it adds and removes watches only under the `claude-guardrail` and `claude-memory` keys, and a failed `auditctl` read stops the run.
  - `claude-guardrail-ack`: it posts only a change that no `.deb` md5, `main` dotfiles render or quiet settings key explains. A failed post retries next run.
  - `claude-dotfiles-mirror`: it records a tag only when the operator's key signed it and it descends from the last record.
  - `claude-config-render`: it renders only the verified commit, a refused publish keeps the last version, and no session starts without its file.
  - `claude-weekly-summary`: one post per ISO week; a week already posted posts nothing, and a failed post records nothing.
  - `claude-update`: it runs once a week for at most 5 minutes, a failed run leaves the launcher on the version it found, and daniel-server updates only after a good run on daniel-box.
  - `sync-artifacts`: only on the artifacts node, one run at a time, deleting only what the peer already deleted.
  - `claude-memory-sync`: one-way and read-only at the target, skipped while the source `MEMORY.md` is empty.
  - `claude-triage@`: only the operator changes the poll mode from its pinned value, and `claude-triage-pins.j2` pins the cost, turn, time and daily-run caps.
  - `homelab-claude-restart@`: its per-workload and daily restart caps are pins no inventory value moves, and only the operator touches `/etc/claude-restart/hold`.
  - `claude-clone-sync` and `claude-dotfiles-sync`: the clone sync skips unless the clone is a clean `master`; the dotfiles sync refuses a source without the agent variant.
  - `claude-worktree-sweep`: a host that lists this component lists `worktree-sweep` too, or the unit fails.
  - `claude-fanout-server-lander`: it starts each eligible PR once, and `land.sh` pins the merge to the head it checked.
  - `claude-pipeline-timeline`: a failed pull joins the last copy, a failed `gh` read pages, and the unit's start timeout bounds a run.

This component ships Claude Code's host setup. Its `templates/`, `files/` and
`defaults/main.yml` sit beside this file. The renderer loads
`defaults/main.yml` beneath `component.yml`'s `defaults:`, and each host's `package.yml` reaches
the component's templates and defaults with `component: claude-code`. This file holds the rules
for what they render. `docs/claude/sessions/claude-code-host-units.md` holds the detail and the reasons, under the same
headings, and `docs/claude/sessions/claude-code-rc-caps.md` holds the record behind the caps.

## The host packages own it: an edit here changes both hosts' next package version

`hosts/components/claude-code/` ships Claude Code's host half in `homelab-daniel-server`
and `homelab-daniel-box`. The dotfiles repo installs the operator's own Claude Code, and
`homelab-claude-update.timer` updates it.

- **The packaged units are named `homelab-*`**, and a template that names a sibling unit reads the
  name from a variable. `claude-stop-alert@`, `fanout-alert@`, `claude-triage@` and
  `claude-triage-report-alert@` keep their names, because other tools start them by name.
- **A toggle decides each subject a host can switch off.** That subject's files, outputs and enable
  links all carry the toggle's `when:`. The agent user is the exception: the users arm takes no
  `when:`, so switching the agent off means deleting the host's `users:` entry too.
- **The Remote Control host ships without an enable link** while `claude_code_rc_enabled` is
  false, and reconcile never restarts it (`policy: manual`).
- **The lander, triage and the restart broker take their settings from a pins file**,
  `hosts/components/claude-code/templates/claude-land-pins.j2` or `claude-triage-pins.j2` beside it. A block var would pin nothing,
  because the host package renderer puts the inventory above a component's defaults.
- **Root writes nothing in the agent's home that the agent could have replaced with a link.**
  `claude-agent-setup` calls `claude-agent-home` to write as the agent. Where root must own a step, it
  opens the directory first (`pin`), works through that open handle, and places a file with
  `install -T`. ENFORCED: `hosts/lib/tests/host_baselines/test_claude_agent_home.py`.
- **A credential the agent uses renders under `/run/homelab-secrets`**, never in its home. The package
  ships no link into the home: `claude-agent-setup` makes each link with `point` and removes it with
  `drop`.
- **Triage's token file, `/etc/claude-triage/oauth-token`, may hold a line wrap.** The session script
  joins it without whitespace, so keep that step.
- **Claude's scratchpads are under `/var/tmp/claude-scratch-<uid>`**, which
  `hosts/components/claude-code/tmpfiles.d/homelab-claude-tmp-age.conf.j2` creates and ages.
  ENFORCED: `hosts/tests/claude_code/test_claude_tmp_age.py`.
- ENFORCED: `hosts/lib/tests/host_baselines/test_claude_code_component.py`,
  `hosts/lib/tests/host_baselines/test_claude_code_on_daniel_box.py`,
  `hosts/lib/tests/host_baselines/test_claude_agent_browser.py`.

## The two Remote Control modes are different features

`/remote-control` **inside a session** publishes that session to the phone. `claude rc` **from a
shell** spawns sessions **on demand** up to `--capacity`, so only it lets the phone create one.

## Activating it: stop any hand-run host before deploying, and re-check the trust dialog when a phone session hangs

`claude_code_rc_enabled: true` enables and starts the host; back to `false` stops **and** disables
it and its restart timer, which is the rollback. `hosts/tests/claude_code/test_claude_rc_unit.py` pins both directions.

One prerequisite the host package cannot check, the trust dialog, is in `docs/claude/sessions/claude-code-rc-caps.md`. **Re-run that check after a spawn-mode change, and when a phone session hangs at its start: `homelab-claude-update.timer` upgrades daniel-box every week with no such check.**

**Stop any hand-run host before deploying**: it and the service compete for one account and
directory.

## Monitoring: a timer's schedule and deadline are its `checks:` entry, and the PR that disarms it removes its check file

`OnFailure=homelab-claude-rc-alert.service` pages Discord when the host **crashes**, reusing the shared
`discord_alert_webhook`.

- **That value reaches the alert unit through an `EnvironmentFile=`, never the unit body.**
- **It pages a login dead at start, not one that dies mid-run**, which leaves the host `active`.
- **A timer that stops firing pages through a textfile, because `OnFailure=` sees only a failed
  run**: `ExecStartPost=` from `templates/timer-textfile.j2` writes `<unit>.prom`, and the timer's
  entry in `component.yml` holds its period and deadline. The triage poll is on no list. Its service
  derives the deadline from `claude_code_triage_poll_interval`, which must stay `<N>min`.
- **The PR that disarms a timer adds a `legacy:` entry that removes its check file.** Otherwise
  `HostCheckOverdue` fires on the file the timer leaves.
- **The agent writes only the check files the package hands it**, one for each unit in
  `hosts/components/claude-code/defaults/main.yml:claude_code_agent_check_units`. It cannot remove
  one, so a unit dropped from the list, or a timer it disables, leaves a file that pages.
  ENFORCED: `hosts/tests/claude_code/test_claude_agent_check_files.py`.
- **A session that ends on an API error pages through `claude-stop-alert@<cause>.service`**, which
  the dotfiles repo's StopFailure hook starts, because that hook cannot read the webhook.
  ENFORCED: `hosts/tests/claude_code/test_claude_stop_alert.py`.

## Unit traps: pass `--spawn=`, name `/usr/local/bin` in `PATH`, keep `OOMPolicy=continue`, never swap max 0

`hosts/tests/claude_code/test_claude_rc_unit.py` enforces every unit-shape rule here;
`hosts/tests/claude_code/test_claude_login_slice_caps.py` and
`hosts/tests/claude_code/test_claude_fleet_slice_cap.py` enforce the two slice planes.

- **`--spawn=` must be passed explicitly**, or Claude Code asks on stdin and the host hangs,
  never connected, while the unit reads `active`.
- **`PATH` must name `/usr/local/bin`**, as with cron: without it a spawned session loses `kubectl`
  and `uv` and reports an **empty cluster** rather than failing. The operator's unit also names
  fnm's default alias, because `~/.zshrc` returns before fnm in the non-interactive shell a
  session snapshots, so a session has no `node` without it.
- **`OOMPolicy=continue`**: with the default, `stop`, systemd ends the unit when the kernel kills
  any one process in it, so one runaway test ends every phone session.
- **`claude_code_rc_capacity` bounds session count, not memory**, and `MemoryHigh` throttles rather
  than caps. `claude_code_rc_memory_swap_max` is the ceiling, and **0 is wrong**.
- **`claude_code_rc_pytest_workers` caps one pytest run's fan-out, not the number of runs**, via
  `PYTEST_XDIST_AUTO_NUM_WORKERS` in the unit. **chezmoi's `settings.json` carries
  the same variable** for both users, so keep the two equal. `scripts/lib/run_slots.py` bounds the
  number of runs on daniel-box, at two.
- **A session started with `claude agents` reads none of the unit's directives**: it lands in
  `user-<uid>.slice`. `login-slice-caps.conf.j2` carries the unit's memory caps there for each
  uid in `claude_code_login_uids` and the agent's. A uid that leaves the list loses them.
- **The pytest cap reaches three more places, each through its own file.**
  `pytest-fanout-cap.conf.j2` sets it in every user manager's environment, which
  `systemd-run --user` fan-out batches inherit. `sshd-pytest-cap.conf.j2` sets it with sshd's
  `SetEnv` for every ssh session, `ssh host cmd` and the desktop app's remote server included.
  pam_env reads no `environment.d` file, so the first never reaches an ssh session.
  `tests/xdist_width.py` lowers an explicit `-n` above the cap to the cap.
- **The background-shell pressure reaper is off** (`claude_code_rc_disable_bg_shell_pressure_reap`):
  Node reads the **cgroup**, so `free -m` reads clean while it kills backgrounded Bash tasks.
- **The weekly restart uses `try-restart`**, which never starts a host kept stopped on purpose.
- **`ExecStart=` runs `claude rc` under `files/claude-rc-drop-redraw.sh`**, which keeps the
  once-a-second status redraw out of the journal and execs `claude`, so `claude` stays the main
  process. The unit sets `SyslogIdentifier=claude`, or journald tags every line `drop-redraw`
  and `journalctl -t claude` reads empty. A new redraw shape gets a pattern there, and an event
  line it must keep gets a sample in `hosts/tests/claude_code/test_claude_rc_drop_redraw.py`.
- **A Python timer writes its verdict through
  `hosts/lib/host_lib.py:write_check_textfile`.** node-exporter
  drops every `homelab_check_*` series whose file omits the HELP and TYPE lines the other
  check files declare. The file's mtime still reaches Prometheus, so the only symptom is the
  check's `NotReporting` alert. The `host-check-textfiles-go-through-host-lib` row of
  `tests/repo/census_rows/test_census_rows_python.py` refuses a hand-written series.

## The fleet bound lives on `user.slice`; a drop-in named `50-homelab.conf` ends sessions

`claude_code_fleet_memory_high` / `claude_code_fleet_swap_max` bound both Claude cgroups on
`user.slice`, their shared parent. On daniel-box `claude_code_fleet_memory_max` is a hard limit there
too: the kernel kills the fleet's largest process at 14 GiB. Files on a tmpfs count toward it.
The same drop-in sets
`hosts/components/claude-code/defaults/main.yml:claude_code_fleet_cpu_weight`, which ranks the
fleet below `system.slice`, where k3s runs, while the CPU is contended. A weight on
`user-1000.slice` would rank it only against its siblings under `user.slice`, never against k3s.
`docs/claude/sessions/claude-code-rc-caps.md` has the derivation. **The `Slice=` line takes effect at the next
start**. The unit's `policy: manual` leaves that start to the operator, and it drops the RC host's
sessions.

`claude_code_fleet_oom_score_adjust` (1000) makes a global OOM kill a fleet process before a
pod. A slice cannot carry `OOMScoreAdjust=`, so the two fleet units set it, a
`templates/fleet-user-manager-oom.conf.j2` drop-in sets it on each fleet uid's
`user@<uid>.service`, and the agent's login profile writes it to `/proc/self/oom_score_adj`.
A `lines:` block in `/etc/zsh/zshenv` writes it for every zsh of the operator's, which is why
the component depends on `zsh`. `zprofile` would miss the desktop app's sessions: they start
from `ssh host cmd`, which is no login shell. Keep the comment-only `zprofile` block declared:
the lines arm never removes a block, and aide-check explains only a declared one.
That drop-in must not be named `50-homelab.conf`: reconcile restarts a unit whose
`50-homelab.conf` changes, and restarting a user manager ends that user's sessions.
ENFORCED: `hosts/tests/claude_code/test_claude_fleet_slice_cap.py`.

## Reopen a `claude --bg` session by hand after a reboot

Nothing restarts a background session that a shutdown ended. Run `claude agents` to list them,
then `claude respawn <id>` for each one you want back. Until then the session's phone entry is
dead. The sessions `homelab-claude-rc.service` spawned do not come back either: the host restarts
and spawns new ones. An interactive session that ran `/remote-control` ends with its process, so
resume it with `claude --resume <id>`, then `/remote-control`.

## The agent user

`homelab-claude-agent.service` builds the agent user each host's `package.yml` declares.
`docs/claude/sessions/claude-agent-user.md` has its design. `claude` lands a PR through
`homelab-claude-land@<n>.service`.

- `claude_code_user` (default `sys_user`) is the account `homelab-claude-rc.service` runs as, and the
  unit is sandboxed only when it is not `sys_user`. `claude_code_user_uid` has no default: a host that
  sets `claude_code_user` to the agent sets the uid too, to the one its `package.yml` declares.
- Never use `%U` for the agent's uid. In a system unit `%U` is the service manager's uid, 0,
  whatever `User=` says. `homelab-claude-dotfiles-sync.service` reads
  `hosts/components/claude-code/defaults/main.yml:claude_code_agent_user_uid` instead.
- The operator's unit reads `claude_code_login_uid`, not `claude_code_user_uid`, which daniel-box
  keeps at the agent's uid through a rollback to `ubuntu`. That unit has no `Wants=` on
  `user@<uid>.service`, because that would start the operator's manager where the operator does not
  linger.

## The artifacts node's two timers

`homelab-sync-artifacts.timer` and `homelab-claude-otel-health.timer` ship only on
`artifacts_k8s_node` (daniel-box). Each script renders its deadline from its own minute default, so
that default must stay `*/N`. The keys the k8s roles also read are in `estate/vars.yml`, so a change
to one ships in the next daniel-box package and through `promote`. The package creates the
directories the artifacts pod mounts. `k8s/roles/artifacts/CLAUDE.md` documents how the sync behaves.

## The contracts below are the short form

`docs/claude/sessions/claude-code-host-units.md` has each one in full under the same heading, with what a run
does, the reasons and the tests that hold it. Read a unit's section there before you change the unit.

## Autonomous-role contract (`claude-guardrail-audit`, the audit watches on the guardrail paths)

- **Scope:** auditd watches under the keys `claude-guardrail` and `claude-memory`, one per listed path
  that exists, and no rule under any other key
  (`hosts/tests/repo_crons/test_claude_guardrail_audit.py::test_a_watch_the_list_dropped_is_removed_and_other_keys_are_kept`).
  Never move the watches to a rules file: `augenrules` stops at the first watch whose directory is
  missing, which also drops the hardening rules.
- **Mode:** `claude_code_guardrail_audit_enabled`. The timer ships either way, so that false reaches a
  run that removes the watches.
- **Authoritative sources:** `auditctl -s`, `auditctl -l` and the two rendered path lists.
- **Abort valves:** a run stops at its first failed `auditctl` read and loads nothing.
- **Evidence:** `journalctl -t claude-guardrail-audit`, `claude-guardrail-audit.prom` and
  `/var/log/audit/audit.log`.
- **Next-run review:** before adding a path, check that a write to it is rare, because each one is a
  shipped record.

## Autonomous-role contract (`claude-guardrail-ack`, the post for each unexplained guardrail change)

- **Scope:** every file under `claude_code_guardrail_audit_paths`, never the memory stores. It posts
  only a change that nothing explains, and masks secrets in the diff
  (`hosts/components/claude-code/files/claude_guardrail_ack.py:mask_line`,
  `hosts/components/claude-code/tests/test_claude_guardrail_ack.py::test_a_hand_edit_to_a_hook_is_posted_with_its_secret_masked`).
- **Mode:** `claude_code_guardrail_ack_enabled`. False keeps the state directory.
- **Authoritative sources:** the md5sums inside the published `.deb` and chezmoi's render of the
  dotfiles repo's `origin/main`. Never reconcile's `applied.json`: it records a hand-installed version
  too.
- **Abort valves:** a failed post or a failed render leaves the kept copies, so the next run judges the
  same changes
  (`hosts/components/claude-code/tests/test_claude_guardrail_ack.py::test_a_failed_post_is_retried_on_the_next_run`).
- **Evidence:** the post, one `unexplained:` line per file under `journalctl -t claude-guardrail-ack`,
  and `claude-guardrail-ack.prom`.
- **Next-run review:** a post with an obvious source needs a new explanation, not a mute.

## Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)

- **Scope:** a root-owned bare mirror of the dotfiles repo. A run records the newest tag in
  `verified.json` only when the operator's key signed it and its commit descends from the last record
  (`hosts/components/claude-code/tests/test_claude_dotfiles_mirror.py::test_a_tag_without_the_operators_signature_is_refused`).
  The key is a literal in `hosts/components/claude-code/templates/claude-dotfiles-allowed-signers.j2`.
- **Mode:** `claude_code_dotfiles_mirror_enabled`. False keeps the mirror and the record.
- **Authoritative sources:** the fetched tags, `git verify-tag` and the last `verified.json`.
- **Abort valves:** a refused tag leaves the last record in place
  (`hosts/components/claude-code/tests/test_claude_dotfiles_mirror.py::test_a_newer_tag_on_an_older_commit_is_refused_and_the_last_is_kept`).
- **Evidence:** `journalctl -t claude-dotfiles-mirror` and `claude-dotfiles-mirror.prom`.
- **Next-run review:** report a tag the operator did not sign. Never add its signer.

## Autonomous-role contract (`claude-config-render`, T2's Claude Code config from the verified tag)

- **Scope:** `render` runs as `claude-triage-render` with no network and builds the settings from the
  verified commit. `publish` runs as root, keeps only the deny floor
  (`hosts/components/claude-code/files/claude_config_render.py:floor`) and merges each overlay over it. A root
  `ExecStartPre=+` step installs the interpreter, because the render user cannot download.
- **Mode:** `claude_code_config_render_enabled`. False keeps the last published version, which the
  sessions go on reading.
- **Authoritative sources:** the mirror's `verified.json` and tree, and the packaged overlays. Nothing
  in the stage is trusted until `publish` has checked it.
- **Abort valves:** a refused publish keeps the last version
  (`hosts/components/claude-code/tests/test_claude_config_render.py::test_a_refused_publish_keeps_the_last_version`),
  one a session's lock blocks waits for the next run, and no session starts without its file
  (`hosts/components/claude-code/tests/test_claude_triage_session.py::test_no_session_starts_without_the_published_settings`).
- **Evidence:** `journalctl -t claude-config-render`, `source.json` beside the published files, and
  `claude-config-render.prom`, which says that the timer runs, not that the newest tag is published.
- **Next-run review:** compare `source.json` with the mirror's `verified.json`. A gap that outlasts a
  few runs means a held lock or a stage that fails a check.

## Autonomous-role contract (`claude-weekly-summary`, one post a week about the unattended runs)

- **Scope:** it reads the run records its config lists and posts one message about the ISO week before
  its own. A new kind of record needs a reader in `READERS` and a row in
  `hosts/components/claude-code/templates/claude-weekly-summary.json.j2`. Text a session or an alert wrote is defused
  before it is posted
  (`hosts/components/claude-code/tests/test_claude_weekly_summary.py::test_a_mention_in_a_diagnosis_or_an_episode_is_defused`).
- **Mode:** `claude_code_weekly_summary_enabled`.
- **Authoritative sources:** triage's `runs/<episode>.json`, the Renovate agent's `runs.jsonl` and the
  run's own `posted.json`.
- **Abort valves:** a week already posted posts nothing, and a failed post records nothing
  (`hosts/components/claude-code/tests/test_claude_weekly_summary.py::test_a_failed_post_reports_down_and_the_next_run_posts_again`).
- **Evidence:** the post, `journalctl -t claude-weekly-summary` and `claude-weekly-summary.prom`.
- **Next-run review:** read each post for an unreadable count or a harness problem.

## Autonomous-role contract (`claude-update`, the weekly update of the operator's Claude Code)

- **Scope:** the operator's `~/.local/bin/claude`. The agent user, triage, the Renovate agent and the
  desktop app each have a copy this run never touches. Extend the update in the PR that sets
  `claude_code_user` to the agent
  (`hosts/tests/host_checks/test_claude_update.py::test_the_update_covers_the_copy_the_phone_host_runs`),
  and before you make a practice of launching fan-out batches as `claude`, which no check notices.
- **Mode:** `claude_code_update_enabled`. The PR that sets it false takes the host out of the two alert
  rules' `hosts:`.
- **Authoritative sources:** the release channel in the operator's `settings.json`.
- **Abort valves:** a failure, a timeout or a version that does not start puts the launcher back
  (`hosts/tests/host_checks/test_claude_update.py::test_a_failed_update_keeps_the_version_it_found`).
  daniel-server changes nothing without a good run on daniel-box from the last day. The script holds
  `~/.local/state/claude-update.lock`, and each batch phase waits for it.
- **Evidence:** both versions under `journalctl -t claude-update`, and `claude-update.prom`, which stays
  red until a clean run.
- **Next-run review:** when batches fail in a new way early in the week, compare those versions first.

## Going back to the Claude Code version before

`docs/claude/sessions/claude-code-host-units.md` has the steps, under this heading. Two of them are easy to
miss: a plain `stop` of `homelab-claude-update.timer` does not last, because reconcile starts an
enabled timer again, so mask it. After a rollback on daniel-box, mask it on daniel-server too.

## Autonomous-role contract (`sync-artifacts`, a mirror of another host's tree)

- **Scope:** `rsync --delete` of each `artifacts_peer_sources` tree into daniel-box, then a copy of the
  star list to the peer. It deletes on daniel-box only what the peer has already deleted.
- **Mode:** always on, on `artifacts_k8s_node` alone. Removing a peer's entry stops its sync.
- **Authoritative sources:** the peer's tree, and daniel-box's own star list.
- **Abort valve:** a `flock`, and `BatchMode` ssh with a connect timeout, so an unreachable peer fails
  the run rather than hanging it.
- **Evidence:** `journalctl -t sync-artifacts` and `sync-artifacts.prom`.
- **Next-run review:** before adding a peer source, check that its `path` holds only artifacts, because
  `--delete` makes the copy match it.

## Autonomous-role contract (`claude-memory-sync` overwrites a store on another host)

- **Scope:** `rsync --delete` of `claude_code_memory_sync_dir` (follows `claude_code_user`) to
  `claude_code_memory_sync_target_dir` (the operator's store)
  on `claude_code_memory_sync_target`, one-way, by the operator's decision. The copy
  strips every write bit from the target (`--chmod=a-w`), so a memory a daniel-server session
  tries to write fails at once; `docs/claude/sessions/claude-memory-sync.md` has why.
- **Mode:** `claude_code_memory_sync_enabled`, true only in `hosts/daniel-box/vars.yml`; false
  drops the timer and its units from the next package version.
- **Authoritative sources:** the source store on this host. The target's own contents never
  decide anything, because `--delete` makes them match the source.
- **Abort valve:** the unit skips unless the source `MEMORY.md` is non-empty.
- **Evidence:** `journalctl -u homelab-claude-memory-sync` lists each file a run changed or
  deleted; a failure pages Discord, and `claude-memory-sync.prom` pages a timer that stopped. A run the
  empty-index condition skips writes no file either, so an empty store pages too.
- **Next-run review:** after a run that deleted files, read its journal list before the next
  run. A deletion the source store did not intend is restored only from the source host.

## Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)

- **Scope:** one episode per run, diagnose-only
  (`hosts/components/claude-code/tests/test_claude_triage_session.py::test_the_session_is_diagnose_only_and_capped`).
  Its one action is a request to restart an allowlisted workload. The broker replaces its verdict
  file on every start, so the runner reads it only when it changed during the request.
- **Identity:** the controller, `claude-triage-ctl`, alone may start the units. The session user,
  `claude-triage`, has no GitHub token and no start right, and reaches the network only through
  `hosts/components/t2-egress/`
  (`hosts/lib/tests/components/test_t2_egress_component.py::test_each_session_unit_checks_its_own_uid_is_fenced_before_it_starts`).
- **Mode:** `claude_code_triage_enabled`, and `claude_code_triage_poll_mode`, whose pin in
  `hosts/components/claude-code/templates/claude-triage-pins.j2` equals the default
  (`hosts/tests/claude_code/test_claude_triage.py::test_the_template_pins_equal_the_defaults`).
  To disarm the trigger, land `shadow` in both places. To stop it before that lands, run
  `sudo systemctl stop homelab-claude-triage-poll.timer` (**operator-only**).
- **Authoritative sources:** Prometheus's firing `ALERTS`, never Alertmanager, and the broker's verdict
  file. The session's result is untrusted data.
- **Abort valves:** the cost, turn, time and daily-run caps in the pins file, and a lock that holds runs
  to one at a time. The runner enforces the daily cap, because polkit lets the controller start a run
  without the poller
  (`hosts/components/claude-code/tests/test_claude_triage_run.py::test_the_daily_cap_stops_a_run_before_any_session_starts`).
- **Evidence:** the record and transcript under `/var/lib/claude-triage-ctl/state/runs/`, the report
  under `/a/<host>-claude-triage/`, and a Discord page for every run. Keep each field the session wrote
  in a code span there, so that it holds no link and no mention
  (`hosts/components/claude-code/tests/test_claude_triage_page.py::test_session_text_stays_inside_code_spans`).
  `ClaudeTriageNotDiagnosing` covers a run that finds nothing, because that run still exits 0.
- **Next-run review:** before widening the scope or a cap, read the last week's records.

## Autonomous-role contract (`homelab-claude-restart@`, a restart of one allowlisted Deployment)

- **Scope:** one `kubectl rollout restart` of the Deployment that `restart_allowlist` names in
  `hosts/components/claude-code/templates/claude-triage-pins.j2`. List only a one-replica rolling Deployment that a failed
  restart leaves serving, alone in its role and outside the alert plane
  (`hosts/tests/claude_code/test_claude_restart_allowlist.py::test_a_deployment_a_restart_could_take_down_is_flagged`).
- **Identity:** root, because only root reads the k3s admin kubeconfig. Only the triage controller may
  start the unit, and it may only start it
  (`hosts/tests/claude_code/test_claude_restart_broker.py::test_only_the_triage_controller_may_start_the_broker_and_only_start_it`).
- **Mode:** `claude_code_restart_enabled`. To stop the broker without a landing, run
  `sudo touch /etc/claude-restart/hold` (**operator-only**); removing the file releases it.
- **Authoritative sources:** the pinned allowlist, the live Deployment and its Flux Kustomization, and
  `/var/lib/claude-restart/log.jsonl`.
- **Abort valves:** a per-workload and a daily cap, both pins
  (`hosts/tests/claude_code/test_claude_restart_broker.py::test_an_inventory_value_cannot_list_a_workload_or_raise_a_cap`).
  It refuses during the weekly reboot's mute, because a failed restart would page nobody, and while
  the Deployment is mid-rollout or its Kustomization is not Ready.
- **Evidence:** one `RESTART-RESULT:` line per run under `journalctl -t claude-restart`. A restart whose
  Deployment kept its generation reads as failed, because kubectl prints success for an identity that
  cannot write
  (`hosts/components/claude-code/tests/test_claude_restart.py::test_a_restart_that_changed_no_generation_fails_and_still_counts`).
- **Next-run review:** before listing another workload, read `log.jsonl` for what the restarts did.

## Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)

- **Scope:** a `--ff-only` pull of the agent's clone, then its venv if the lock moved, and a pull and
  `chezmoi apply` of the operator's dotfiles.
- **Mode:** `claude_code_agent_user_enabled` gates both, and `claude_code_agent_dotfiles` the second.
- **Authoritative sources:** the clone's `git status`, `origin/master` and the dotfiles upstream.
- **Abort valve:** the clone sync skips unless the clone is a clean `master`
  (`hosts/tests/claude_code/test_agent_clone_fast_forward.py::test_the_agents_work_in_progress_is_left_alone`), and
  the dotfiles sync refuses a source without the agent variant
  (`hosts/tests/claude_code/test_agent_dotfiles.py::test_a_source_without_the_agent_variant_is_refused`).
- **Evidence:** `journalctl -u homelab-claude-{clone,dotfiles}-sync` and the two check files, which say
  that the timer runs, not that the clone is current.
- **Next-run review:** a clone that skips run after run has work in progress on it. Finish or retire
  that work, rather than resetting the clone.

## Autonomous-role contract (`claude-worktree-sweep`, the agent's merged worktrees)

- **Scope:** what `hosts/components/worktree-sweep/CLAUDE.md` lists, in the agent's clone and as the
  agent. The run reaps no claim
  (`hosts/tests/repo_crons/test_worktree_sweep_cron_reports_its_exit.py::test_a_sweep_as_the_agent_prunes_its_own_clone_and_does_not_reap`).
  A host that lists this component lists `worktree-sweep` too, or the unit fails on a missing script.
- **Mode:** `claude_code_agent_user_enabled`. `HostCheckOverdue` fires after false until the check file
  is deleted.
- **Authoritative sources:** `git worktree list`, origin/master and the holders socket.
- **Abort valves:** the pruner's own, as for the operator's sweep.
- **Evidence:** `journalctl -u homelab-claude-worktree-sweep` and `claude-worktree-sweep.prom`. The unit
  imports no Healthchecks.io key, so that the agent never holds it.
- **Next-run review:** after a page, check that no removed worktree held unlanded work.

## Autonomous-role contract (`claude-fanout-server-lander`, a landing with no session behind it)

- **Scope:** it starts `land.sh` for each daniel-server batch's PR that
  `scripts/dev/fanout_lib/autoland.py:problems` passes and
  `scripts/dev/fanout_lib/operator_hold.py:hold` does not hold, each from its own `origin/master`
  worktree. It also sweeps finished batches' worktrees and pages once for a coordinator project
  with a parked batch that no session holds.
- **Mode:** `claude_code_fanout_server_lander_enabled`. False leaves every server batch at its PR, and
  the PR that sets it also deletes the `FanoutBatchNeedsInput` rule and its delay in
  `scripts/dev/fanout_lib/notify.py:gauge_counts`. `fanout.py land-server --dry-run` starts nothing.
- **Authoritative sources:** daniel-server's review records and the open PRs as this pass reads them.
- **Abort valves:** a PR is started once, and `land.sh` refuses a second landing of a live one. The unit
  sets `LAND_REQUIRE_BRANCH_PREFIX`, which pins the merge to the checked head, and
  `LAND_REQUIRE_AUTHOR`.
- **Evidence:** one `eligible` or `ineligible` line per PR under
  `journalctl -u homelab-claude-fanout-server-lander`. An unreadable daniel-server exits 0, because the
  host is off for maintenance. An unreadable GitHub exits 1 and pages.
- **Next-run review:** before widening the rule, read a week of `ineligible` reasons and verdicts.

`KillMode=process` in the unit is load-bearing. The detached landing leaves a user-manager
service's cgroup only, so a system unit's default kill would end it when the oneshot exits.
`--primary` is `claude_code_operator_checkout`, never `claude_code_rc_workdir`: git refuses the agent's
clone as dubious ownership, and `ubuntu` cannot write to it.

## Autonomous-role contract (`claude-pipeline-timeline`, a daily snapshot of the PR timeline)

- **Scope:** a daily `scripts/dev/pipeline_timeline.py` run, which appends its rows to
  `~/.local/state/pipeline-timeline/<UTC date>.jsonl` and copies daniel-server's review records with a
  read-only `rsync`. It changes no repository, cluster or GitHub state.
- **Mode:** `claude_code_pipeline_timeline_enabled`. False keeps the snapshots.
- **Authoritative sources:** GitHub, the review records, the landing ledger and the lander's journal.
- **Abort valves:** the unit's start timeout. A failed pull joins the last copy, and a failed `gh` read
  fails the unit and pages.
- **Evidence:** `journalctl -u homelab-claude-pipeline-timeline` and `claude-pipeline-timeline.prom`.
- **Next-run review:** a run must succeed within `claude_code_pipeline_timeline_days` minus one days, or
  the rows of the days between are lost with the journal.

## The root helpers: read `docs/claude/claude-tooling.md` before you change a helper, its allowlist or its grant

`docs/claude/claude-tooling.md` holds the grant.
rootq reads root-only host state through a sudo line, and the
agent user reaches it through `homelab-rootq.socket`. Read that page before you change a
helper, its allowlist or its grant.
