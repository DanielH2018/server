# `hosts/components/renovate-agent` — the unattended Renovate agent

A daily systemd timer that spends one headless Claude Code session
(`claude -p "/renovate-prs"`) on the open Renovate PRs of this repo and of
`DanielH2018/dotfiles`, then posts a Discord digest that names each PR as `server#N` or
`dotfiles#N`.
Its digest is the only report of what is open and what needs manual work.
`hosts/components/github-checks/` pages when Renovate itself stops or cannot look up a
dependency. No job reports an update stuck in the dashboard's pending section, or a PR Renovate
closed unmerged while the dashboard still lists its update
(`hosts/components/github-checks/component.yml:DECIDED: no check reports an update stuck`).

`homelab-daniel-box` ships it.

The four bounds on a run and where the session works, what the Discord digest measures, the alive
tile's exit-code and token plumbing, how to exercise the wrapper without arming anything, the
modules `files/` ships, the lander, and the denylist marker's own history are in
`docs/repo/renovate/renovate-agent-bounds-and-digest.md`.

## Arming it

The package ships the scripts, config, prompt and units whatever the flag says.
`renovate_agent_enabled` alone decides whether the timer's enable link ships, and setting
it back to `false` makes reconcile stop **and** disable the timer. That is the rollback, and
`hosts/tests/repo_crons/test_renovate_agent_unit.py` pins that both directions stay wired.

**A disarmed agent tells Prometheus so.** The package ships `renovate-agent-disarmed.prom` in
node_exporter's textfile directory. `HostCheckOverdue` stays quiet
on the check while the marker reads 1, and the package stops listing the check, so
`CheckNotReporting` does too. A run started by hand while disarmed therefore pages nothing a day
later. Arming removes the marker and lists the check again.

The component default is `false`, and `hosts/daniel-box/vars.yml` sets it `true`, so the
agent runs daily on daniel-box. Arming it on another host is a decision with a spend attached and a blast radius — the
lander deploys what the session picks — not a sign the component is unfinished. The session's
own GitHub token and Claude credential are declared outputs, so the render refuses the host's
package while either has no file; `docs/repo/renovate/renovate-agent-bounds-and-digest.md` has the checklist.

**The session can neither push nor merge.** It runs as `renovate-agent`, with a read-only
token, in its own clone, inside `homelab-renovate-agent-session.service`. The runner runs as
`renovate-agent-ctl`, which alone holds the write token and may start the session and lander
units; it starts the session and waits for it (`files/renovate_session.py`). It closes, comments on, re-runs or
refreshes a PR only by writing a request file, which the runner carries out with its own token
after the session ends (`files/run_requests.py`). A `refresh` ticks Renovate's rebase box with
`scripts/dev/renovate_rebase.py`, after the landings. The runner ticks the same box, at once, for
a PR whose landing was refused for a stale base (`files/branch_rebuild.py`). When the primary
checkout's landing code was older than master's, the runner waits for `homelab-checkout-sync`
instead, and never starts it (`files/checkout_wait.py`).
It reaches the network only through the T2 egress proxy, `hosts/components/t2-egress/`: the
nftables fence refuses every other connection its uid opens, squid admits only the hosts its
config lists, and the session unit refuses to start unless the fence holds its uid's rules.
The fence's one other opening is the loopback OTLP collector, where the session's telemetry
goes with `process.owner=renovate-agent` and `session.kind=renovate`.
It lands nothing: it nominates a PR with a `land` request, and after the session ends the
runner starts `renovate-agent-land@<n>.service` for each nomination, which runs `land.sh` as
`sys_user` on a PR the lander re-checks itself. A dotfiles PR goes to
`homelab-renovate-agent-land-dotfiles@<n>.service` instead, which runs no `land.sh` and deploys
nothing (*The dotfiles repository* in the contract below). When the time limit, the spend limit or a kill
stopped the session partway (operator ruling 2026-12-23), or it ended in an error, the runner
starts no landing and no refresh.

**The session's tooling converges before each run.** `homelab-renovate-agent.service` runs
`/usr/lib/homelab/renovate-agent-setup` as root through `ExecStartPre=+`. It gives the controller
the session's toolchain under `/var/lib/renovate-agent-tools` (the operator's uv, uvx, prek,
claude_guard, claude_worktree and hooks, the pinned Python and Claude Code) and the clone at
`/var/lib/renovate-agent-clone`. The session reads both through its group and cannot write
them. The controller runs every command that writes into them, and only while no run holds the
lock. Each copy replaces the last one, so a file the operator deletes leaves the session's copy
too. The setup fails when the copied claude_guard has no working `shfmt`, which that guard needs
to read a command
(`hosts/lib/tests/components/test_session_toolchain.py::test_a_guard_copy_without_a_working_shfmt_fails_the_setup`).

**The session carries the shared guard hooks and a deny floor.** The session passes
`/var/lib/homelab-claude-config/current/renovate.json` with `--settings`, and refuses to start
without it. claude-code's `claude-config-render` publishes that root-owned file from the
verified dotfiles tag, merged with this component's overlay,
`hosts/components/renovate-agent/files/claude-settings-overlay.json`. The overlay registers three
hooks, which run the controller's copy of the operator's hooks: claude-guard on Bash, the
permission-request guard, and `protect-secrets` on the file tools. It also denies `sudo` and
edits to the session's own settings, hooks and claude_guard, and it disables bypass mode. The
render adds the operator's deny list and, because the wrapper runs the session in auto mode, the
operator's `autoMode` deny rules, environment and `classifyAllShell`. The file holds no allow
rules, because the operator's carry `/home` paths that `ProtectHome=` hides. Its `env` is the
overlay's own: Claude Code telemetry to `127.0.0.1:4317` with no prompt or tool content. A
dotfiles change reaches the session at the next tag the operator signs, never from `main`. The
claude-code component's `CLAUDE.md` has the render's contract.
`homelab-renovate-agent-setup.service` runs the setup at
boot and when the script changes, so the toolchain exists while the agent is disarmed. At boot,
names may not resolve until Pi-hole starts in the cluster, so a failed run retries every minute
and gives up after 10 starts in 15 minutes, paging once. The setup
removes any settings or hooks copy left in the session's home, where Claude Code would still load
it; `claude-guardrail-audit` watches both paths, and `claude-guardrail-ack` posts a copy that comes
back. The overlay, the render, the setup script and its
unit are on both landers' approval lists
(`hosts/components/claude-code/templates/claude-land-approval-paths.j2`, and `hosts/` in
`hosts/components/renovate-agent/files/t2-approval-floor`).

There is deliberately **no restart on a package install**: the session's unit is `policy:
manual`, because a run costs money and changes the fleet. Start one by hand
(**operator-only**):

```bash
sudo systemctl start homelab-renovate-agent && journalctl -u homelab-renovate-agent -f
```

## Autonomous-role contract (it merges and deploys with no human in the loop)

Its authority is written down so an edit to the prompt,
the caps or the schedule cannot quietly widen it.

- **Scope / exclusions:** the repo's open PRs authored by `app/renovate`, worked through the
  `renovate-prs` skill and landed through the lander. **Never** a PR by another author
  (ENFORCED twice: the lander's own author check, and its unit's
  `LAND_REQUIRE_AUTHOR=app/renovate`, which `land.sh --arm-merge` reads —
  `scripts/deploy_tools/land_lib/merge.py:_require_author`;
  `hosts/tests/repo_crons/test_renovate_agent_unit.py::test_the_lander_pins_land_sh_to_renovates_prs`
  pins both, and the wrapper's census, to `hosts/lib/renovate_identity.py`, the one module
  that names Renovate's GitHub logins). **Never** a landing of a PR that changes a path on
  `files/t2-approval-floor`, the one list every T2 lander reads, or whose branch
  another account pushed to, without the operator's approval of its head. Two changes to a floor
  path need no approval: a digest-only image bump, and a routine change (*What is routine* below).
  The lander pins `land.sh` to the head it checked through `LAND_REQUIRE_HEAD`, and refuses
  a soak status `renovate[bot]` did not post (ENFORCED:
  `hosts/components/renovate-agent/tests/test_renovate_floor.py`).
  **One retry of each cause per PR per run**, for two causes in either order, so a PR's landing
  starts at most three times.
  The first cause is stale landing code: land.sh refused to merge because the primary checkout's
  landing code is older than master's. The runner waits until the checkout carries the newest
  master commit that changed landing code, for at most 30 minutes in the whole run and never past its deadline. Then the
  lander repeats every check above. **Never** a retry once the PR closed or its head moved, and
  **never** a start of the sync by the runner (operator ruling 2026-12-24; ENFORCED:
  `hosts/components/renovate-agent/tests/test_checkout_wait.py`).
  The second cause is a stale base: land.sh refused the head because master changed one of the
  PR's files. It is never retried for a head the operator approved, because a rebuild voids the approval.
  Renovate rebuilds the branch and the runner waits for the new head's CI, for at most an hour and
  never past the run's deadline. Then the runner starts the lander again, and it repeats
  every check above on the new head and pins it. **Never** an update pushed by our own account, which
  the pusher check holds for approval. **Never** a retry on a head whose soak status has not
  passed or was lost in the rebuild (a PR that never had one may land, operator ruling
  2026-12-24), or on one that changes other lines than the head the session nominated: a
  rebuild can pick up a newer version, which waits for the next session (ENFORCED:
  `hosts/components/renovate-agent/tests/test_branch_rebuild.py`).
  **Never** a push or merge by the session: its token has no
  contents write, so a `manual —` work order ends as a hand-off in the digest
  (`hosts/tests/repo_crons/test_renovate_agent_identity.py` pins the user and the token's route).
  **Never** a session in the primary
  checkout or in a tree it can write: it works in the controller's clone, read-only, and **never a PR whose title OR BRANCH carries `k8s_autodeploy: false`**.
  That phrase is renovate.json's denylist marker, not a work order: the roles behind it
  (authelia, traefik, crowdsec, …) are denied because a failed deploy is one `probe.py health`
  cannot see, so the "look" the denial asks for is a person and not this session's gated land.
  The prompt leaves such a PR open and puts its `land.sh` command in the digest, and reads
  `headRefName` beside the title because the marker can survive in the branch alone.
  The lander reads the denied roles from `scripts/dev/k8s_autodeploy_counts.py --denylist` in
  the primary checkout, and refuses when that command fails or prints no list.
  It also refuses a branch that carries the marker, whatever the session nominated
  (`hosts/components/renovate-agent/tests/test_land_renovate_pr.py::test_each_check_refuses_the_pr_that_breaks_it`).
  `tests/deploy/test_renovate_per_package_manual_rules_carry_the_denylist_marker.py` asserts
  the marker sits on exactly the per-package rules whose pin a denied role owns. Which rules carry
  it, and the three rounds that got the marker into a title, are on the docs page.
- **What is routine** (operator ruling 2026-12-22, `files/renovate_floor.py:Routine`): a version
  bump of a Python development tool in `uv.lock` and `pyproject.toml` whose every file has been on
  PyPI for 7 days, and a digest-only bump of homelab-mcp's base image that passed Renovate's soak
  and whose digest Docker Hub has served under that tag for 3 days.
  The lander judges what the files hold at the PR's merge base and head, never the title, a label
  or the branch name. One path that is not routine makes the whole PR need approval. A package that
  `[project] dependencies` pull in is never routine, because `promote` runs it beside its tokens and
  it writes every manifest and host package. A development tool still runs as the operator's user
  on daniel-box, which the operator accepted with the 7 days. The rule is Renovate's alone:
  `homelab-claude-land@` and any lander that sets `LAND_APPROVAL_PATHS` refuse the same change
  (`hosts/components/renovate-agent/tests/test_renovate_routine.py::test_a_lander_that_reads_the_floor_file_still_refuses_a_routine_change`).
- **The dotfiles repository** (operator ruling 2026-12-27: every small update lands unattended). The
  same run reads its open Renovate PRs, and `files/land_dotfiles_pr.py` lands the ones the session
  nominates. *Small* means that every changed line is a version, digest or commit bump in a file
  that `files/dotfiles_pins.py:PIN_FILES` lists, with no new major version. That covers CI actions,
  test packages, container images and the tools installed on the machines. An image digest must also
  have been on Docker Hub under its tag for 7 days. Anything else needs the operator's approval of
  the head.
  **Never** a PR by another author, from outside a `renovate/` branch, without a passed `gate`, or
  without Renovate's own passed `renovate/stability-days` status, whose absence refuses too.
  **Never** a head another account pushed, without that approval. **Never** another head than the one
  checked: GitHub's merge call carries its SHA. **Never** a push to the branch, so a PR that `main`
  has overtaken is refused, and Renovate is asked to rebuild it for a later run
  (ENFORCED: `hosts/components/renovate-agent/tests/test_land_dotfiles_pr.py` and
  `test_dotfiles_pins.py` beside it).
  **Never** a `chezmoi apply`. The landing still reaches the `claude` user on both servers: its
  `claude-dotfiles-sync` timer pulls `main` and applies it within 15 minutes. The operator's own
  account changes only when some session or the operator applies.
  **Never** another write there: the runner's and the session's tokens cover this repo alone, so the
  runner refuses every other request for a dotfiles PR
  (`hosts/components/renovate-agent/tests/test_run_requests.py::test_a_request_its_repository_does_not_take_is_refused`).
  The lander merges with the operator's own login, as `land.sh` does here. The two repositories share
  `max_prs` and the run's deadline. A landing that goes wrong stops only its own repository's rest,
  and a dotfiles repository that cannot be read stops nothing: the digest says so.
- **Mode (explicit + reversible):** `renovate_agent_enabled`, which ships `false` and daniel-box sets `true` (see *Arming
  it* above; `test_renovate_agent_unit.py` pins both directions).
- **Authoritative sources:** each repository's open PRs authored by `app/renovate` before and
  after the session, both landers' verdict files, CI's own verdict through `land.sh`, and the
  health gate `land.sh` runs.
  Never the session's closing paragraph — it reads confident whatever happened.
- **When it runs:** once a day, at the `renovate-agent` check's `on_calendar` in `component.yml`: after
  Renovate's nightly window, and on Sunday after the weekly reboot's no-promotion window closes
  (`hosts/tests/repo_crons/test_renovate_agent_unit.py::test_the_daily_run_starts_after_renovates_window_and_the_reboots`).
- **Abort valves:** `renovate_agent_max_prs`, `renovate_agent_run_timeout_s`, the systemd
  `renovate_agent_unit_timeout` backstop, and `renovate_agent_budget_usd` as a runaway catch.
  The templates read each cap, and the permission mode, from the literals in
  `templates/renovate-agent-pins.j2`, which is on the lander's approval list, so an edit
  to the host's `vars.yml` moves none of them. The same file pins both users, the controller's home and the
  exchange directory. The defaults hold the same values for the docs fragments
  (`hosts/tests/repo_crons/test_renovate_agent_unit.py::test_an_inventory_value_moves_no_cap`).
  `docs/repo/renovate/renovate-agent-bounds-and-digest.md` has why each is the var it is and why the budget
  must never be the one that binds.
- **Required evidence:** a Discord digest whose headline is the before/after PR delta, and which
  names each PR the runner retried with how the retry ended, plus the
  `renovate-agent.prom` verdict, written only on exit 0 to node_exporter's textfile directory
  from a root-run `ExecStartPost`: the agent's own user has no write there and must
  not gain it. `CheckNotReporting` reads it, and `RenovateAgentLandsNothing` fires after 14
  sessions in a row that had an open PR of this repo and landed none; a dotfiles landing does not reset the count. `docs/repo/renovate/renovate-agent-bounds-and-digest.md`
  has the full delta vocabulary, the crash path, and why a `permission denials:` line is the one
  to act on.
  A digest the host could not deliver waits in `<STATE_DIR>/discord-spool/` and goes out,
  marked as delayed, at the start of the next daily tick, a quiet skip included.
  The session's transcript is kept as `<STATE_DIR>/transcripts/<run time>.jsonl`, the newest 30
  of them, and the digest names it.
- **Next-run review:** before raising a cap or widening the prompt, read the last week's
  digests for what the sessions actually resolved and what they timed out on. The session's
  own 2700-second wall clock in `templates/renovate-agent-pins.j2` is an estimate from runs
  that landed in-session, and `duration_ms` in `last_session.json` holds each session's
  measured time. The 14 daily sessions from 2026-11-25 to 2026-12-09 ran 45 to 157 seconds,
  but none of them merged a PR, so they do not measure the case the wall clock bounds.
