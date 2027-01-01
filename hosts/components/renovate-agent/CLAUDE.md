# `hosts/components/renovate-agent` — the unattended Renovate agent

A daily systemd timer that spends one headless Claude Code session
(`claude -p "/renovate-prs"`) on the open Renovate PRs of this repo and of
`DanielH2018/dotfiles`, then posts a Discord digest that names each PR as `server#N` or
`dotfiles#N`. Its digest is the only report of what is open and what needs manual work.
`homelab-daniel-box` ships it. The session can neither push nor merge: it nominates a PR, and a
lander lands it.

The four bounds on a run and where the session works, what the Discord digest measures, the alive
tile's exit-code and token plumbing, how to exercise the wrapper without arming anything, the
modules `files/` ships, the lander and its retries, and how the denylist marker stays readable are
in `docs/repo/renovate/renovate-agent-bounds-and-digest.md`.

## Autonomous-role contract (it merges and deploys with no human in the loop)

Its authority is written down so an edit to the prompt,
the caps or the schedule cannot quietly widen it.

- **Scope:** the repo's open PRs authored by `app/renovate`, worked through the
  `renovate-prs` skill and landed through the lander.
- **Never** a PR by another author
  (ENFORCED twice: the lander's own author check, and its unit's
  `LAND_REQUIRE_AUTHOR=app/renovate`, which `land.sh --arm-merge` reads —
  `scripts/deploy_tools/land_lib/merge.py:_require_author`;
  `hosts/tests/repo_crons/test_renovate_agent_unit.py::test_the_lander_pins_land_sh_to_renovates_prs`
  pins both, and the wrapper's census, to `hosts/lib/renovate_identity.py`, the one module
  that names Renovate's GitHub logins).
- **Never** a landing of a PR that changes a path on
  `files/t2-approval-floor`, the one list every T2 lander reads, or whose branch
  another account pushed to, without the operator's approval of its head. Two changes to a floor
  path need no approval: a digest-only image bump, and a routine change (*What is routine* below).
  The lander pins `land.sh` to the head it checked through `LAND_REQUIRE_HEAD`, and refuses
  a soak status `renovate[bot]` did not post (ENFORCED:
  `hosts/components/renovate-agent/tests/test_renovate_floor.py`).
- **Never** a push or merge by the session: its token has no
  contents write, so a `manual —` work order ends as a hand-off in the digest
  (`hosts/tests/repo_crons/test_renovate_agent_identity.py` pins the user and the token's route).
- **Never** a session in the primary
  checkout or in a tree it can write: it works in the controller's clone, read-only.
- **Never a PR whose title OR BRANCH carries `k8s_autodeploy: false`**.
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
  the marker sits on exactly the per-package rules whose pin a denied role owns. Which rules keep
  the marker readable is on the docs page.
- **No landing after a stopped session.** When the time limit, the spend limit or a kill
  stopped the session partway (operator ruling 2026-12-23), or it ended in an error, the runner
  starts no landing and no refresh.
- **One retry of each cause per PR per run**, for two causes in either order, so a PR's landing
  starts at most three times. The causes are stale landing code and a stale base. *The lander* on
  the docs page has each wait and its limit.
  - Stale landing code: **never** a retry once the PR closed or its head moved, and
    **never** a start of the sync by the runner (operator ruling 2026-12-24; ENFORCED:
    `hosts/components/renovate-agent/tests/test_checkout_wait.py`).
  - A stale base is never retried for a head the operator approved, because a rebuild voids the
    approval. **Never** an update pushed by our own account, which
    the pusher check holds for approval. **Never** a retry on a head whose soak status has not
    passed or was lost in the rebuild (a PR that never had one may land, operator ruling
    2026-12-24), or on one that changes other lines than the head the session nominated: a
    rebuild can pick up a newer version, which waits for the next session (ENFORCED:
    `hosts/components/renovate-agent/tests/test_branch_rebuild.py`).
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
  it* below; `test_renovate_agent_unit.py` pins both directions).
- **Authoritative sources:** each repository's open PRs authored by `app/renovate` before and
  after the session, both landers' verdict files, CI's own verdict through `land.sh`, and the
  health gate `land.sh` runs.
  Never the session's closing paragraph — it reads confident whatever happened.
- **When it runs:** once a day, at the `renovate-agent` check's `on_calendar` in `component.yml`: after
  Renovate's nightly window, and on Sunday after the weekly reboot's no-promotion window closes
  (`hosts/tests/repo_crons/test_renovate_agent_unit.py::test_the_daily_run_starts_after_renovates_window_and_the_reboots`).
- **Abort valves:** `max_prs`, `run_timeout_s`, the systemd
  `unit_timeout` backstop, and `budget_usd` as a runaway catch.
  The templates read each cap, and the permission mode, from the literals in
  `templates/renovate-agent-pins.j2`, which is on the lander's approval list, so an edit
  to the host's `vars.yml` moves none of them. The same file pins both users, the controller's home and the
  exchange directory. No inventory value moves a cap
  (`hosts/tests/repo_crons/test_renovate_agent_unit.py::test_an_inventory_value_moves_no_cap`).
  `docs/repo/renovate/renovate-agent-bounds-and-digest.md` has why each is the var it is and why the budget
  must never be the one that binds.
- **Required evidence:** a Discord digest whose headline is the before/after PR delta, and which
  names each PR the runner retried with how the retry ended, plus the
  `renovate-agent.prom` verdict, written only on exit 0 to node_exporter's textfile directory
  from a root-run `ExecStartPost`: the agent's own user has no write there and must
  not gain it. `CheckNotReporting` reads it, and `RenovateAgentLandsNothing` fires after 14
  sessions in a row that had an open PR of this repo and landed none; a dotfiles landing does not reset the count.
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

`hosts/components/github-checks/` pages when Renovate itself stops or cannot look up a
dependency. No job reports an update stuck in the dashboard's pending section, or a PR Renovate
closed unmerged while the dashboard still lists its update
(`hosts/components/github-checks/component.yml:DECIDED: no check reports an update stuck`).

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

There is deliberately **no restart on a package install**: the session's unit is `policy:
manual`, because a run costs money and changes the fleet. Start one by hand
(**operator-only**):

```bash
sudo systemctl start homelab-renovate-agent && journalctl -u homelab-renovate-agent -f
```

## What a run is made of

The runner runs as `renovate-agent-ctl`, which alone holds the write token and may start the
session and lander units. It starts `homelab-renovate-agent-session.service`, which runs as
`renovate-agent` with a read-only token, in its own clone (`files/renovate_session.py`). The
session closes, comments on, re-runs or refreshes a PR only by writing a request file
(`files/run_requests.py`).

The session reaches the network only through the T2 egress proxy, `hosts/components/t2-egress/`: the
nftables fence refuses every other connection its uid opens, squid admits only the hosts its
config lists, and the session unit refuses to start unless the fence holds its uid's rules.
The fence's one other opening is the loopback OTLP collector, where the session's telemetry
goes with `process.owner=renovate-agent` and `session.kind=renovate`.

The session carries the shared guard hooks and a deny floor from a root-owned settings file, and
refuses to start without it. Its toolchain and clone converge before each run, and it cannot write
either one. *The session's own identity* on the docs page says how both are built.
