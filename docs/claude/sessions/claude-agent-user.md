# Claude as its own UNIX user on daniel-box

Claude sessions on daniel-box run as a dedicated `claude` UNIX user instead of `ubuntu`. The
operator approved the design on 2026-10-04. This page describes the design that runs, the rules
it follows, and the decisions behind it. It replaces the `claude-unix-user-plan_2026-10-04.html`
artifact as the durable copy, because `prune-artifacts.sh` deletes an artifact 30 days after its
last update (#3657).

The page is arranged by topic. The order the work shipped in, and the decisions that only
describe that delivery, are in [the delivery history](../../archive/claude-agent-user-delivery.md).

One part of the design stays out of this page. The repo is public, and the per-path inventory of
what a session reaches as `ubuntu` stays private. See
[What this page leaves out](#what-this-page-leaves-out).

## Status

The slice numbers are the order the work shipped in. Other pages cite a slice by its number,
so each row names the section that holds its rules.

| Slice | What it delivers | Section | State |
|---|---|---|---|
| 1 | A read-only `claude` user an operator can open a session as | [Entering as `claude`](#entering-as-claude) | Done |
| 2 | Claude opens PRs under its own GitHub identity | [The agent's GitHub identity](#the-agents-github-identity) | Done |
| 3 | Merged agent work lands and deploys through a lander unit | [Landing through the lander](#landing-through-the-lander) | Done |
| 4 | The phone host `claude-rc.service` runs as `claude` | [The phone host and `claude_code_user`](#the-phone-host-and-claude_code_user) | Built. daniel-box still runs it as `ubuntu`: `hosts/daniel-box/vars.yml:claude_code_user`. |
| 5 | The homelab-ui login, the agent's browser, and a fan-out agent on daniel-server | [The fan-out agent on daniel-server](#the-fan-out-agent-on-daniel-server), [Which batches run as `claude`](#which-batches-run-as-claude), [The homelab-ui login](#the-homelab-ui-login), [The agent's own browser](#the-agents-own-browser) | Built. Peer users were dropped. |
| 6 | Retire Claude sessions as `ubuntu` | [Sessions that start as `claude`](#sessions-that-start-as-claude) | Plain `claude` runs as the user who types it, and the dotfiles functions `claude-agents` and `claude-shell` start as `claude`. The caps render for both users. The fan-out starts its ordinary batches as `claude` ([Which batches run as `claude`](#which-batches-run-as-claude)). Background jobs start as `ubuntu`. |
| 7 | A pre-merge dry run without secrets | [A pre-merge dry run](#a-pre-merge-dry-run) | Built. daniel-box's host package writes the agent's dry-run kubeconfig. |
| Triage | A monitor alert starts an unattended run that diagnoses, fixes, lands and reports | [Alert-triggered triage](#alert-triggered-triage) | Slices 1 and 2 built: a run started by hand works on daniel-box, and the poller starts one when a routed alert fires. |

Each part ends in a check that can be run and a variable that turns it back off.
[Checking and rolling back](#checking-and-rolling-back) lists both.

## Why a separate user

A Claude session acts on text it reads: issues, PR comments, web pages, logs and tool output.
Any of that text can carry an injected instruction. The design assumes that some session
follows one, and limits what that session can do without leaving a record.

A session that runs as `ubuntu` has every right the operator's uid has. The split removes
three kinds of reach:

- **The operator's credentials and personal data.** Every file the operator's uid can read is
  readable by the session, and a session can send what it reads off the host.
- **The privilege the operator's session holds.** That includes sudo, so a session can reach
  root without a commit.
- **Code execution in the primary checkout's jobs.** `homelab-checkout-sync` and the crons
  that commit from the primary checkout run in a git directory that `ubuntu` owns, and a
  session as `ubuntu` can change its `.git/config`. See the rules below.

Each of these lets an injected session take data or reach root and leave no commit behind.
[What the `claude` user cannot do](#what-the-claude-user-cannot-do) lists what replaces each
right the agent gives up.

### What the split cannot close

**A merged deployable change reaches root, whatever the agent's uid.** Each host's
`homelab-updater` installs its host package as root. Flux applies k8s manifests with
cluster-admin rights, and a manifest can schedule a privileged pod that mounts the host's
filesystem. An agent whose
change merges and deploys therefore runs code as root on the nodes.

Only a human approval on every merge closes that path. The operator rejected that gate, for the
reasons in
[The decision: a visible trail, not a merge gate](#the-decision-a-visible-trail-not-a-merge-gate).
The split makes the path visible instead. Every change that reaches root needs a signed commit by
`claudemachineacct1`, a CI run and a lander record.

The approval gate in the lander has limits of its own. It requires the operator's approval only for the paths
on its list and the modules the landing process imports. Code that runs only after the checks,
such as the deploy itself, falls under the root chain above.

## The template: `renovate-agent`

The repo already ran one Claude agent as a separate user. The `renovate-agent` component
creates `renovate-agent` with its own home under `/var/lib`, its own clone, its own copies of
`uv` and `claude_guard`, a hardened unit, and a GitHub token that cannot push. A polkit rule lets
it start one lander unit, which runs root-owned code as `ubuntu` and re-checks the PR.

The `claude` agent reuses that shape: its own identity script in
`hosts/components/claude-code/`, and a lander of the same shape.

## Rules the design follows

- **A broker never runs code from the agent's tree as `ubuntu`.** Broker code is root-owned and
  acts only on `origin/master` or the operator's checkout. This rules out a brokered `--check`
  or `--dry-run` over the agent's clone, because both decrypt SOPS.
- **The agent has its own clone.** git checks that the current uid owns the git directory,
  the worktree and the `.git` file (git 2.43, `setup.c` `ensure_valid_ownership`). Group ownership and
  the `setgid` bit do not pass that check, and a shared `.git/config` lets either user run code as the
  other.
- **The agent belongs to none of `ubuntu`, `sudo`, `adm`, `docker`, `lxd` or `kvm`.** Its
  groups are `systemd-journal`, `worktree-holders`, `homelab-rootq` and `ssh-users`. Without
  `adm` or `systemd-journal`, `journalctl` shows the agent only its own units. The operator
  granted `systemd-journal` after a secrets scan of the journal (`claude_code_agent_journal_access`).
- **The agent has no sudo grant. Its root services are two sockets: the worktree holder scan
  and the read-only root inspector.** The
  operator granted the scan on 2026-10-10 (#4021) and ruled the same day that a socket replaces
  the sudo grant it first used (#4297). Under `NoNewPrivileges=yes`, sudo cannot gain root, so
  no `claude-rc.service` session could use that grant. `worktree-holders.socket` listens on
  `/run/worktree-holders.sock`, mode 0660, group `worktree-holders`. For each connection
  systemd runs the helper as root: `/usr/lib/homelab/worktree-holders`, from the
  `worktree-holders` component. The helper reads the caller's uid
  from `SO_PEERCRED` and reports only under that user's root in `/etc/worktree-holders.json`.
  For the agent, that root is its own clone, so a worktree removal in `/var/lib/claude/server`
  sees an `ubuntu` process inside the tree. The `worktree-holders` component renders the map from a
  per-host copy of the agent users that host's package declares under `users:` (#4295, #6831), and
  the helper refuses a uid the map does not name. Adding or removing a host's agent edits that host's
  list in `hosts/components/worktree-holders/component.yml` too, and
  `hosts/tests/repo_crons/test_worktree_holders_install.py` fails while the two differ.
  `claude-agent-setup` puts each present agent in the group. A session started before its user joined the group falls back to the
  unprivileged scan until it restarts. `sudo -n true` still fails.

  The operator approved the second socket on 2026-10-29 (#6350), for the same reason: the
  operator's `rootq` runs through sudo, which `NoNewPrivileges=yes` stops in a
  `claude-rc.service` session. `homelab-rootq.socket` listens on `/run/homelab-rootq.sock`,
  mode 0660, group `homelab-rootq`. For each connection systemd runs
  `/usr/local/libexec/homelab-rootq-socket` as root. The helper reads one request line of at
  most 4200 bytes, refuses a verb outside rootq's, a `..` component and any malformed line,
  and runs `/usr/local/sbin/homelab-rootq`, so the allowlist and the redaction are the sudo
  path's own. The agent runs `rootq-socket`, which takes `rootq`'s verbs. The group is the
  whole grant, so unlike the holder scan there is no per-user map. A session sees the group
  after `claude-rc.service` restarts. `docs/claude/claude-tooling.md` (*The
  agent's socket*) has the protocol, and the approval list names the helper, the client and
  both units.
- **The agent has its own GitHub identity and signing key.** A PR author cannot approve their
  own PR, so any approval gate needs a second identity.
- **Remote Control needs one interactive step.** It requires a claude.ai `/login`, and without a
  TTY it exits with `Workspace not trusted`, so the agent user trusts its working directory once
  by hand.

## Entering as `claude`

The `claude` user has home `/var/lib/claude`, and `claude_code_agent_user_enabled`, true by
default, switches it on. The operator enters as `claude` with
`sudo machinectl shell claude@ /bin/bash -l`.

A session as `ubuntu` on daniel-box runs a command as `claude` with
`ssh claude@daniel-box '<command>'` or `ssh claude@daniel-server '<command>'`. The login takes
daniel-box's machine key, from daniel-box's address alone, and gives no terminal. A command
sent this way reads no login profile, so one that needs the profile's exports runs under
`bash -lc`. A command that acts in the agent's clone goes through this login: `ubuntu` runs no
git and no code in `/var/lib/claude/server`.

- **The clone stays current.** `claude-agent-setup` clones `~/server` when it is missing.
  `homelab-claude-clone-sync.timer` fast-forwards it as `claude` every
  15 minutes and moves only a clean `master`, because
  a change to `ui_mcp.sh`, `ui_login.py` or `.claude/hooks/` ships no host package version. The
  script is `hosts/components/claude-code/files/claude-clone-sync.sh`, and it re-syncs the
  `.venv` and the collections when a pull moves their lock files. The hook shim and the
  homelab-ui launcher run from that clone, so a stale clone breaks both.
- **The agent has commit hooks.** The agent's setup installs a pinned `prek` and `uvx` beside
  `uv`. `claude-agent-setup` runs `prek install` in the clone, which covers
  every worktree made from it, so the agent's commits run gitleaks and the commit-time ratchets.
  It re-runs the install while any shim `prek.toml`'s `default_install_hook_types` names is
  missing, so a clone made before `commit-msg` joined the list gains that shim.
  `renovate-agent` gets the binary but no hooks.
- **`~/.claude` is `drwx------ claude:ubuntu`.** `claude-agent-setup` sets that mode on every
  run, because the directory holds the session's login. [The read grant](#the-read-grant)
  widens it for the operator's group.
- **A detached landing logs per user.** The log directory is `/tmp/homelab-landings-<user>`, so
  one user's directory never blocks the other's `land.sh --detach`.
- **The Claude Code installer runs with `CLAUDE_INSTALL_ALLOW_SUDO=1`**, because the installer
  refuses to run under a sudo guard otherwise.

To take the commit hooks off the agent, run `prek uninstall` as `claude` in `~/server`. Removing
the hook-install task does not remove the hook. A broken hook refuses every agent commit, and
`--no-verify` is denied at the permission layer, so `prek uninstall` is the only way past one.

## The agent's GitHub identity

- **A machine user account, not a GitHub App.** The account is `claudemachineacct1`, a write
  collaborator, because a personal-account repo has no lower role.
- **Both hosts' signing keys are registered on it** as Signing Keys. The account it replaced,
  and the issue numbers GitHub hides with that account, are in
  [the delivery history](../../archive/claude-agent-user-delivery.md#the-account-the-agent-replaced).
- **Its token is a classic `public_repo` token.** GitHub does not support fine-grained tokens
  for a collaborator on another personal account's repo. The token is stored in SOPS as
  `claude_code_agent_gh_token`, so `secrets/secret_rotation.yml` tracks it.
- **No ruleset requires a review.** The "master review gate" ruleset (24514824, created
  2026-10-05) required one approving review on a PR to master, and the operator deleted it on
  2026-10-11. The "master CI gate" ruleset carries a `pull_request` rule with zero approvals,
  which makes every change to master arrive as a PR, from any account.
- **Only the admin role and Renovate update master.** Ruleset 27167149, created 2026-11-13
  under dotfiles#967 D12, restricts updates to master and bypasses `RepositoryRole:5` and
  `Integration:2740`. claudemachineacct1 can therefore merge nothing itself, and GitHub's
  auto-merge, which applies no bypass, leaves a PR from either account `BLOCKED`. Every agent
  PR reaches master through `homelab-claude-land@`, so `land_lib/policy.py` sees each one.
  `github-ruleset-drift.sh` pins the ruleset.
- **To restore the review gate,** create a ruleset on `refs/heads/master` with one
  `pull_request` rule: `required_approving_review_count: 1`, `dismiss_stale_reviews_on_push:
  true` and `require_last_push_approval: true`. Its bypass actors were
  `RepositoryRole:5:pull_request` and `Integration:2740:pull_request`. The commit that deleted
  it removed its arm from `github-ruleset-drift.sh`, so revert that commit's drift-check hunks
  with the new ruleset id.
- **`land.sh` merges every PR directly.** `land.sh --arm-merge` waits for CI, then merges
  through the REST endpoint, pinned to the head SHA it checked. It arms no auto-merge, because
  auto-merge merges whatever head is green when CI finishes, not the head the policy checked.
- **Renovate's `platformAutomerge` is off.** GitHub's auto-merge applies no bypass, so it
  cannot merge past the update restriction. Renovate's own merge call, as a bypass actor,
  lands an automerge on its next run rather than the moment CI passes.
- **The "agent branch fence" ruleset restricts branch writes.** It restricts creating, updating
  and deleting every branch except `refs/heads/master` and `refs/heads/worktree-claude+**`. The
  admin role and Renovate bypass it. The master CI gate's `pull_request` rule keeps master to
  merged PRs. The "Default" ruleset excludes that prefix too, so the agent can force-push and
  delete its own branches. `EnterWorktree` turns `/` in a worktree name into `+`, so a
  `claude/<slug>` worktree gets the branch `worktree-claude+<slug>`.
- **`github-ruleset-drift.sh` covers the branch fence,** including its bypass list.

Rejected alternatives:

- A fork-based agent. The repo's interaction limit is `collaborators_only`, and the Actions
  policy holds every external contributor's CI run for approval.
- A deploy gate that refuses agent-merged ranges. A refused merge still sits on `master`,
  where the operator's sessions pull and run it.
- The `renovate-approve` app. It would give a third party approval rights on the repo.

**A trap:** the token has no `workflow` scope, and GitHub compares a pushed branch with the
default branch. A branch based on a `master` older than the latest `.github/workflows/` change is
refused as a workflow edit, even when its own commits touch no workflow. Rebase onto the tip of
`master` before pushing.

## Landing through the lander

The agent has its own `homelab-claude-land@.service`, not a template shared with Renovate's
lander. The checks and the merge live in `land.sh`, and the lander does not re-implement them.

- **The landing policy lives in `land.sh`.** The settings change nothing when unset. With
  `LAND_REQUIRE_AUTHOR` set, every merge path is pinned to the head SHA `land.sh` checked, the
  head branch must carry `LAND_REQUIRE_BRANCH_PREFIX` and target `master`, a PR touching a path
  in `LAND_APPROVAL_PATHS` refuses, and a `DEPLOY_HOLD` refuses before the merge. A PR that
  changes a module the lander imports refuses too, and so does one that can run code on import
  with no import line, such as a non-empty `__init__.py` or a symlink.
  `--verdict-file` writes `PENDING`, then the final `VERDICT:` or `STOPPED:` line and a
  `cause=` line, which the handing-off `land.sh` records in the agent's own verdict log.
- **The unit** `homelab-claude-land@.service`, a `hosts/components/claude-code` template that the
  host packages of daniel-box and daniel-server ship, runs `land.sh` as `ubuntu` with the policy
  pinned to `claudemachineacct1`, the `worktree-claude+` prefix and a root-owned approval-paths file. The pins are literals in
  `templates/claude-land-pins.j2`, so no inventory value moves them. A polkit rule lets `claude`
  start only `homelab-claude-land@<n>.service`.
  `scripts/validate/render_lib/units.py` node-checks every `*.rules.j2`.
  `claude_code_lander_enabled`, true by default, switches the unit and the rule on. A PR lands
  from the host its session runs on, and the landing turn serializes the two hosts' landings.
- **An approval-list PR lands when the operator's latest review approves its head SHA.** An
  approval of an older commit refuses, and so does a later `CHANGES_REQUESTED`.
- **The agent's side.** `land.sh` run as `claude` starts the unit and reports the unit's verdict
  as its own, so the `land-after-merge` skill works unchanged. The hand-off is a convenience, not
  a boundary: an agent that skips it has no privileges to land with. `cc-wait` is copied to the
  agent the way `claude_guard` is.
- **A landing that fails pages Discord** through `OnFailure=homelab-alert@%n.service`,
  because the session that started it may be gone (#4602). So does a landing refused for
  any reason but the approval list, since nothing re-runs the unit.
- **A refusal for want of the operator's approval leaves the unit inactive and pages
  nothing.** `land.sh` exits 77 for it alone, and the unit lists 77 in
  `SuccessExitStatus=`, so `SystemdUnitsFailed` stays quiet too. The `land.sh` that handed
  the PR over reads the refusal from the verdict file and exits 77. A fan-out batch then
  ends `needs-input`, which pages on its own (`scripts/dev/fanout_lib/notify.py`). To land
  the PR through the lander, approve the head, then start `homelab-claude-land@<n>` again.
- **A fan-out batch that stops on any state but `done` pages Discord too**, as
  `fanout-alert@<unit>:<state>.service`. A batch is a user unit, so it can neither name a
  system unit in `OnFailure=` nor read the webhook. Its `ExecStopPost=`
  (`scripts/dev/fanout_lib/notify.py`) starts the alert instead, and the polkit rule
  `50-claude-fanout-alert.rules` lets `ubuntu` and each agent user start it for the paging
  states only.
- **A session that ends on an API error pages Discord with its own message**, as
  `claude-stop-alert@<cause>.service` (#6021). The StopFailure hook runs as a user and cannot
  read the webhook, so it starts the alert, and the polkit rule `50-claude-stop-alert.rules`
  lets `ubuntu` and each agent user start an instance named `[a-z0-9_]+` and nothing else.
  The message speaks about a session. Before this unit the hook borrowed `fanout-alert@`,
  whose body pointed at `fanout.py place status`.

### The approval floor

The approval list is a floor. It keeps the explicit grant points and the gate itself. The agent's
own components (`claude-code`, `renovate-agent`),
`host_lib.py` and the vars files are not on it, so a PR changing them lands without the
operator.

**A fan-out PR the floor refuses is the coordinating session's to read and land.** The operator
asked on 2026-12-26 for the unattended batches to run as `claude`, and for their PRs to land
with no approval of the operator's wherever that is possible. Asked the same day whether to
remove the list as well, the operator kept it, so that somebody reads such a change before it
lands. Three rules apply:

- The launcher keeps a batch whose issues cite a listed path on the operator's account
  (`scripts/dev/fanout_lib/routing.py:held_paths`), so few such PRs are the agent's.
- A PR of the agent's that reaches a listed path anyway ends `refused` with cause
  `needs-approval`. The session that coordinates the batch reads its whole diff, then lands it
  with a plain `land.sh` as `ubuntu`. It does so only after that refusal.
- No session gives the operator's approval on GitHub.

So the floor stops the agent's lander from landing such a change that nobody read. A person or
the coordinating session reads it first.

`hosts/components/claude-code/templates/claude-land-approval-paths.j2` is the source of
truth, with a reason beside each entry. It holds:

- the lander itself: the list template, the unit template, the polkit rule template and the
  pins template, all under `hosts/components/claude-code/templates/`, and
  `hosts/components/claude-code/component.yml`, which ships them
- `scripts/deploy_tools/land`, a prefix that covers `land.sh`, `land.py`, `land_*.py` and
  `land_lib/`
- `pyproject.toml`, `uv.lock`, `uv.toml` and `.python-version`, which set the interpreter and
  the packages `uv run` syncs before `land.py` starts
- `.github/`
- the code two CI jobs run while a step holds the job's write-scoped token: `prek` in `ci.yml`
  runs `scripts/dev/tested_tree.py`, and `images` in `promote.yml` runs
  `scripts/deploy_tools/ci_images.py`. The list names each script and every module it imports.
  `hosts/tests/repo_crons/test_ci_token_code_needs_approval.py::test_code_run_with_a_write_token_is_listed`
  derives the set from the two jobs. The operator added them on 2026-11-20.
- `hosts/components/host-hardening/` and `hosts/components/sshd/`, which hold the sudo cache,
  ssh and the operator's login
- `secrets/.sops.yaml`, which names the public key of each machine that can decrypt, and
  `secrets/values/`, which holds the secrets. The operator added the folder on 2026-12-23.
- alert-triggered triage: every `templates/claude-triage*` template, which includes the pins
  template that sets the run's caps, the rule `templates/50-claude-triage.rules.j2`,
  `files/claude_triage_run.py` and `files/claude_triage_poll.py`, all under
  `hosts/components/claude-code/`. The operator added them on 2026-10-15. Later slices let
  a triage run land its own fixes with nobody watching, so it must not be able to raise its own
  caps.
- the Renovate agent's grant points under `hosts/components/renovate-agent/`: the T2 floor
  `files/t2-approval-floor`, the code that checks a PR against it and the lander unit and rule
  that land one, the runner that carries out the session's requests and swaps in its
  read-only token, the token and config templates, `templates/renovate-agent-pins.j2`, which
  sets the caps and the permission mode as literals, the prompt, the unit and timer, and
  `component.yml`. The operator added them on 2026-11-13 with the guardrails plan's B1. The
  setup script and its boot unit joined on 2026-11-14 (#8392). The server-owned half of the
  session's Claude Code settings, `files/claude-settings-overlay.json`, replaced the full
  settings file on 2026-11-15, so no unapproved PR weakens the session's deny floor. The component's defaults, tests and `CLAUDE.md` stay off.
- `hosts/components/host-lib/component.yml`, which ships the Python modules the listed scripts share.
  The operator added it on 2026-12-21.
- `k8s/roles/cluster-base/` and its path after the rename, `k8s/roles/cluster-base/`,
  the agent's read-only cluster RBAC. The operator added it
  on 2026-10-16. Flux applies `cluster-base` on
  merge, so this entry holds a change under that directory for the operator. It does not cover a
  binding that another role renders. The `read-only-identity-is-bound-only-to-read-roles` row of
  `tests/k8s/rendered_properties/test_rendered_properties.py` covers those: it fails when any role binds the
  identity, or a `system:serviceaccounts` group that contains it, to a role outside the
  read-only set.

Two choices keep the floor from being bypassed through the inventory:

- The list is literal in the template, not a variable.
- `hosts/components/claude-code/templates/claude-land-pins.j2` pins the unit's checkout,
  branch prefix, required author and approver, and the Unix user the polkit rule admits. The
  unit, the polkit rule and the agent's profile import it, so no inventory value repoints the
  lander. Each pin is a literal. A pin that templated the agent profile's variables resolved
  from the inventory and pinned nothing.

**The floor is not a barrier to root.** A host package installs as root, so a change under an
unlisted `hosts/` path reaches root without approval. A true root barrier would put `hosts/`
itself on the list.

The list does not name the modules the landing process imports, such as `scripts/lib/` and
`scripts/deploy_tools/`. The policy derives that set when it runs, from the modules it has loaded,
and refuses a PR that changes one or adds a file that would shadow one. It also refuses any
compiled module file: a `__pycache__/` path, a `.pyc` or an extension module. Python loads a
`.pyc` file in place of unchanged source and an extension module before the `.py` beside it, and
a loaded module's `__file__` names the source either way, so the loaded set cannot see them.
`gate_hits` in `scripts/deploy_tools/land_lib/policy.py` holds the rule, and the
`no-compiled-module-file-is-tracked` row of `tests/repo/census_rows/test_census_rows_text.py`
refuses such a file on any branch.

## The phone host and `claude_code_user`

`claude_code_user` (default `sys_user`) names the account `claude-rc.service` runs as.
daniel-box still sets it to `ubuntu`, because switching restarts the host and needs one
interactive `/login` as `claude`. The variable routes the unit's `User=`, `Group=`, `HOME`,
`PATH`, `KUBECONFIG`, `ExecStart` and `WorkingDirectory`, and `claude_code_memory_sync_dir`.
`homelab-claude-update.service` needs no routing, because it updates the operator's Claude Code
and the agent's.

- **Hardening renders only for a non-operator user.** `ProtectHome=tmpfs`, `NoNewPrivileges=yes`
  and `PrivateTmp=yes` render when `claude_code_user` is not `sys_user`. As `ubuntu`,
  `ProtectHome` would hide the unit's own home and checkout, and `NoNewPrivileges` would stop sudo
  in phone sessions. The agent's home sits under `/var/lib`, so `ProtectHome` hides every human
  home without hiding the agent's.
- **A phone session reaches the agent's user manager.** `ProtectHome` also hides `/run/user`.
  `ProtectHome=yes` therefore hid the agent's bus socket, and `systemd-run --user` failed with
  `Failed to connect to bus: Permission denied` (#6764). The unit uses `tmpfs` instead, binds
  back `/run/user/<uid>` alone, and sets `XDG_RUNTIME_DIR` and `DBUS_SESSION_BUS_ADDRESS`. The
  uid is `claude_code_user_uid` in daniel-box's host_vars.
- **The agent takes the operator's user-level config through chezmoi.** [The operator's
  dotfiles](#the-operators-dotfiles) describes it. `claude_code_agent_operator_config` switches
  only the operator import line of the older copied subset, which the component does not ship.
  The
  agent's telemetry carries the resource attribute `process.owner=claude`, so its metrics carry
  the label `process_owner="claude"` and the operator's carry none. That settings `env` replaces
  the whole `OTEL_RESOURCE_ATTRIBUTES` value, so the agent's Remote Control unit passes
  `claude rc --settings` a root-owned file that carries `process.owner` beside
  `session.kind=remote-control` (`hosts/components/claude-code/templates/claude-rc-settings.json.j2`).
  A fan-out session merges the user's own value ahead of its batch labels at unit start
  (`scripts/dev/fanout_lib/telemetry.py:merged_attributes`). The triage and Renovate sessions
  run as their own users, and each overlay names that user in `process.owner`.
- **The memory store is re-copied after every stint as the operator.** `claude-agent-home`
  copies the operator's store into the agent's while the agent's `MEMORY.md` does not exist. It
  also copies it on the first run as the agent after a run as the operator, if the two stores
  differ. A run as the operator sets the flag `claude_code_agent_memory_seed_stale` outside the
  agent's home, and the copy clears it. That copy replaces the agent's store, so a flip of
  `claude_code_user` back to the agent never makes a stale store the `claude-memory-sync` source
  (#8074). Once the host runs as the agent, a later run never overwrites what the agent wrote.
  The copy gives the files to the agent with group `ubuntu` and mode `0640`, and it strips
  `/home/ubuntu/server/` from every copied `.md` so a link reads `docs/<page>.md` and resolves in any
  clone. The `ubuntu` store is not touched.
- **`claude-memory-sync` reads the agent's store** and writes the operator's store on
  daniel-server, where sessions run as `ubuntu`. The target is
  `claude_code_memory_sync_target_dir`. The unit sets `UMask=0027`, which pins group read and
  removes the "other" bits. It cannot widen a file Claude Code creates `0600`.
- **`claude` joins `systemd-journal`,** per the rules above.
- **`claude_code_login_uid` stays at 1000** while any session starts as `ubuntu`, so those
  sessions keep their caps. [Sessions that start as `claude`](#sessions-that-start-as-claude)
  says which still do.

**The first login.** A host switch-over drops live phone sessions and leaves the agent without a
login. Log in once as the agent, in a quiet window:

```bash
sudo machinectl shell claude@ /bin/bash -l
cd ~/server
claude
```

Run `/login`, trust the folder, then exit. The interactive session leaves a
`claude daemon run --origin transient` process behind in the login scope. While that daemon
runs, the host can spawn no phone session, yet the service stays `active` and logs nothing. Kill
the daemon, then restart the host:

```bash
sudo pkill -u claude -f 'claude daemon run'
sudo systemctl restart claude-rc.service
```

A daemon is not a problem in itself: a `claude-agents` session's daemon runs as `claude` beside
the host, and the phone still connects. The cause of the one `/login` leaves is unknown.

### The read grant

`ubuntu` reads the agent's artifacts and memory through one grant in the role. `claude-memory-sync`
runs as `sys_user`, and the artifacts tree is the operator's to read, so both need it. The
artifacts pod may not need it, because its template sets no `securityContext` and the pod runs as
root with `CAP_DAC_OVERRIDE`. The phone-host check in
[Checking and rolling back](#checking-and-rolling-back) tests that read anyway, because a later
hardening of the pod would drop the capability.

- `claude-agent-setup` sets `~/.claude` to mode `0710`. Group `ubuntu` gets traverse but not
  list. The grant relies on `.credentials.json` staying `0600`.
- `~/.claude/projects` and `~/.claude/projects/<key>` get group `ubuntu` and `0710` too. The
  memory directory sits under both.
- `~/.config/chezmoi` is `0710` and its `seed.toml` is `0640`, so the `ubuntu` group can read
  the seed (#6408). `rootq` cannot answer for it, because its ancestor rule refuses every
  directory the agent owns. The seed holds three chezmoi answers and no credential, and
  `chezmoi.toml` beside it stays `0600`.
- `~/.config/gh` and `~/.config/homelab-ui` are `0710` for the same reason. The `ubuntu` group
  can stat the `0600` gh token and homelab-ui login (#6484, #6487). The group gets
  traverse only, so it can neither list the directories nor read the files.
- A task creates `~/.claude/artifacts` and the memory directory as root, owned by the agent,
  `setgid`, with group `ubuntu`. It cannot run as the agent, because the agent belongs to no
  group and so cannot `chgrp` to `ubuntu`. The ACL task runs as root for the same reason. It gives
  each a default ACL of `g:ubuntu:rX`, so files Claude Code writes later inherit the read.
- The ACL task runs after every `file:` task that names those paths or their parents. A `mode:`
  there runs `chmod`, and `chmod` rewrites the ACL mask from the group bits. `0700` sets the mask
  to `---`, which disables every named entry while `getfacl` still lists it.
- A default ACL cannot widen a file's create mode. A file Claude Code creates `0600` gets a mask
  of `---`, so `ubuntu` cannot read it. The check reads a new file as `ubuntu` for that reason,
  rather than reading `getfacl`.

### Couplings

| Coupling | Where |
|---|---|
| `HOME`, `PATH`, `KUBECONFIG`, `ExecStart`, `WorkingDirectory` through `sys_user` | `hosts/components/claude-code/templates/claude-rc.service.j2` |
| `claude_code_login_uid` and `claude_code_login_uids`, which drive the login-slice caps | `hosts/components/claude-code/defaults/main.yml` |
| `claude_code_memory_sync_dir` and the path-derived project key | `hosts/components/claude-code/defaults/main.yml` |
| `artifacts_host_dir` and its bind mount | `estate/vars.yml` |
| Hooks that hard-code `/home/ubuntu`, and `SUDO_ASKPASS` | the dotfiles repo's `~/.claude` sources |
| `/home/ubuntu` literals in repo tooling | the non-test files `git grep -l /home/ubuntu -- '*.py' '*.sh' '*.j2'` lists outside `tests/` (8 on 2026-10-10) |
| The SessionStart banner's other-session list | It reads `git worktree list`, so it shows only sessions in the same clone |

## The fan-out agent on daniel-server

A batch runs on daniel-server as that host's own `claude` user. The operator chose a
full agent user there over an ssh login as `ubuntu`, whose shell has sudo, because a batch needs
a clone, `uv`, Claude Code, a GitHub identity and a signing key.

- **daniel-server.** The claude-code component builds `claude` as on daniel-box,
  minus `claude-rc.service`, the memory copy and the homelab-ui browser and login.
  `claude-agent-setup` writes a root-owned `authorized_keys` whose every line carries `restrict`
  and a `from=` pin to daniel-box's address, so a copy of a key logs in from no other host. It
  holds the operator's machine key, and `claude_agent_ssh_login_enabled: true` adds daniel-box's
  agent key
  (`hosts/tests/claude_code/test_claude_agent_ssh_login.py::test_the_operators_key_logs_in_on_each_host_and_the_peer_key_where_it_is_switched_on`).
  The component carries that second key's public half as `claude_agent_peer_public_key`.
  `claude_code_agent_dotfiles`, true by default, gives the agent the operator's dotfiles.
  A batch needs them: they hold the settings and the claude-guard hook that bound it.
- **daniel-box.** `claude-agent-home` generates the agent's peer key once, as the agent, at
  `claude_agent_ssh_key_path`, and `claude-agent-setup` renders `~/.ssh/config` with one stanza per peer whose switch
  is on: `User claude`, the peer's `server_ip`, `IdentitiesOnly yes` and
  `StrictHostKeyChecking accept-new`.
- **Both hosts.** The agent user lingers, so a batch started with `systemd-run --user`, over ssh
  or from a phone session, outlives the call that started it. The unit reads no login profile,
  so `scripts/dev/fanout_lib/launch.py:unit_environment` passes it each profile export.
  `LAND_HANDOFF_UNIT` stays out, because it names a unit of the batch's host,
  and the review pipeline runs `land.sh` under `bash -l`, which reads it from that host's profile
  (`hosts/tests/claude_code/test_agent_user.py::test_a_fanout_unit_the_agent_starts_carries_every_export_of_its_login_profile`).
- **The Pi** gets no agent user.
  [The delivery history](../../archive/claude-agent-user-delivery.md#peer-users-were-dropped)
  has the ruling.

Bringing a peer up is the operator's job, in this order: apply `claude_code` on daniel-box to
generate the peer key, apply it on daniel-server, run one interactive `/login` as `claude` there,
and register daniel-server's `~claude/.ssh/git_signing_ed25519.pub` on the agent's GitHub account
as a Signing Key. `fanout.py place launch` refuses a host whose key is not registered.

`k8s/roles/qbittorrent/files/apply_prefs.py` stays operator-run.
`scripts/z2m/set_device_option.sh` runs as the agent: it logs in to the broker as the scoped
`mqtt_agent_username`, whose password the claude-code host component renders into
`/etc/homelab/mqtt-agent.json`, and decrypts nothing. The `z2m-device-setting` skill has the
ACL that bounds it.

## Which batches run as `claude`

`fanout.py place launch`, run by the operator's session, starts an ordinary batch of this repo as
`claude` on each host that `scripts/dev/fanout_lib/account.py:AGENT_HOSTS` names. It connects as
`claude@<host>`. The batch then works in the agent's clone, pushes under the agent's GitHub login
and lands through the agent's lander. The run manifest records the account beside the host, so
`status`, `stop`, `clean`, `abandon` and `resume` reach the batch as the same user
(`scripts/dev/tests/fanout/test_fanout_routing.py::test_status_and_stop_reach_a_batch_through_its_own_account`,
`scripts/dev/tests/fanout/test_fanout_routing.py::test_a_batchs_tree_is_removed_from_its_own_accounts_clone`).

Four kinds of batch run as the operator
(`scripts/dev/fanout_lib/routing.py:route`,
`scripts/dev/tests/fanout/test_fanout_routing.py::test_a_batch_the_agent_user_may_not_run_starts_as_the_operator`):

- one whose issues cite a file under `secrets/` or run pytest's `ui` marker, because both need the
  age key;
- one whose issues cite a path that waits on a person before it lands: a path on the approval
  list, or one under `scripts/dev/fanout_lib/own_surface.py:OWN_PATHS`;
- one that continues an open PR on the operator's branch;
- a batch of another repo, because the agent has no clone of it.

`launch --as-operator` runs every batch of one launch as the operator. A host whose `claude`
login fails takes no ordinary batch. `launch` names the failed login and never starts the
batch as the operator instead
(`scripts/dev/tests/fanout/test_fanout_routing.py::test_an_agent_login_that_fails_never_falls_back_to_the_operators_account`).

- **Landing.** A `claude` batch on either host lands its own PR when
  `scripts/dev/fanout_lib/own_surface.py:pr_problems` passes it. The pipeline runs `land.sh` as
  `claude`, which hands the PR to `homelab-claude-land@<n>.service` on that host. The lander
  refuses as `checkout-behind` while the host's checkout is older than master, so the pipeline
  lands the PR again until the checkout catches up
  (`scripts/dev/fanout_lib/review/review_land.py:land`). For any other PR, `place status`
  prints the ssh command that lands it as `claude`. The coordinating session runs that command.
- **Faults the batch does not fix.** The batch opens no issue. It lists each fault under
  `## Found and not fixed` in its PR body, and the review lists each finding it left in its PR
  comment. The coordinating session checks each one against the code, and files in its own words
  what belongs in the register.
- **Going back.** Take the host out of `AGENT_HOSTS`. Its later batches run as the operator,
  and a batch that already runs as `claude` keeps its account until it is cleaned.

## The homelab-ui login

The MCP server logs in as its own Authelia user, `claude-agent`, instead of the operator. A
session that runs as `ubuntu` uses the same account.

- The password is `authelia_agent_password` in SOPS, so `secret_rotation.yml` tracks it (tier
  `assisted`, like `claude-ui`'s). An `ubuntu` session's `ui_login.py` reads it there. The
  `authelia` role never reads it. The role renders the
  digest `authelia_agent_password_argon2`, a SOPS key of its own, so a rotation mints a new
  digest by the procedure in `docs/deploy/secret-rotation.md`, *Authelia user passwords*.
- daniel-box's host package renders the login, with the username, the password and the
  domain, as an output under `/run/homelab-secrets`. `claude-agent-setup`
  links `/var/lib/claude/.config/homelab-ui/credentials.json` to it. The host decrypts the
  values with its own age key, so the agent never holds one.
- The file carries the domain because `ui_mcp.sh` and `ui_login.py` read it from SOPS for the
  operator. The agent can already read the domain from the IngressRoutes its read-only
  kubeconfig covers.
- `ui_login.py` logs in from that file when it exists and from SOPS otherwise. `ui_mcp.sh` takes the domain from `ui_login.py --domain`.
- The account is in no group and has an email address of its own, because Grafana refuses a
  new user whose address another user holds. It signs in to Grafana as a Viewer. Grafana maps
  `admins` to Admin and Headlamp binds `oidc:admins`
  to cluster read access. `claude-ui` copies the operator's groups on purpose and keeps both.
- It reaches a `one_factor` `*.local.<domain>` route from an RFC1918 address, unless the
  entry's `claude_access` in `k8s/services.yml` closes the app to it. On an app it may only
  read, Authelia refuses its writes. It has no TOTP registration, so it cannot open a
  `two_factor` route. It has no public name.
- To switch it off, set `claude_code_agent_user_enabled: false`, which removes the file. To
  revoke the account, delete the `claude-agent` block from the authelia role's
  `users_database.yml` template and redeploy. To rotate the password, follow *Authelia user
  passwords* in `docs/deploy/secret-rotation.md`, which mints the new digest, lands it with
  `--tags authelia`, and then applies `claude_code` to rewrite the file.

## The agent's own browser

The operator's Node, `playwright-mcp` and Chromium sit under
`/home/ubuntu`, which `claude` cannot read, and the operator's homelab-ui registration is
user-scope in their own `~/.claude.json`. `claude_code_agent_homelab_ui_enabled` (true in
daniel-box's host_vars) gives the agent its own copies, through
`homelab-claude-agent-browser.service`, a oneshot the `claude-code` host component ships and
runs as `claude`:

- It installs a pinned Node tarball under `~/.local/share/node`, `@playwright/mcp` at the
  operator's release, and the Chromium that release's playwright pins. The pins are in
  `hosts/components/claude-code/component.yml`'s `defaults:`. `ui_mcp.sh` runs the same
  `playwright-mcp install-browser chromium` at each launch, for the operator too; this run
  keeps the agent's download off the MCP startup.
- It registers `homelab-ui` at user scope in the agent's `~/.claude.json`. The entry
  launches `~/server/scripts/diagnostics/ui_mcp.sh` with `NODE_BIN` set to the agent's Node.
  The registration is not in the repo's `.mcp.json`: a project-scope server waits for an
  approval a phone session cannot give, and it would start a second Chromium in every operator
  session.
- Switching the variable off removes the registration, the Node tree and
  `~/.cache/ms-playwright`.

## Sessions that start as `claude`

Two dotfiles functions open a session as `claude`, each by name. `claude-agents`
runs `sudo machinectl shell claude@ /bin/bash -lc 'cd ~/server && exec claude agents "$@"'`, and
`claude-shell` opens a login shell in the agent's clone. Plain `claude` runs as the user who
types it, in every directory. A
`claude-agents` session runs in `user.slice/user-900.slice/session-<n>.scope` beside
`claude-rc.service`, and the phone host still connects. daniel-server still runs sessions as
`ubuntu`.

- **Caps render for both users.** The component ships the login-slice cap for the operator's
  user ID 1000 while `claude_code_login_uids` names it. Each host's `package.yml` ships the same
  cap for the agent's user ID, which it declares as a literal: 900 on both hosts. The pytest fan-out cap is one `/usr/lib/environment.d` file that every user
  manager reads. Sessions started as either account carry the same `MemoryHigh`,
  `MemorySwapMax` and `PYTEST_XDIST_AUTO_NUM_WORKERS` as `claude-rc.service`, under the fleet
  bound on `user.slice`.
- **A metric counts sessions that run as the wrong account.** `claude-cgroup-metrics.sh`
  writes `claude_uid_processes{uid}` for each uid in `claude_code_watch_uids`, an explicit 0
  included. It counts processes named `claude` by their real uid in `/proc/<pid>/status`.
  daniel-box watches uid 1000. The list defaults to empty, so daniel-server writes no series.
  No alert rule reads the series, so a watched uid running `claude` never pages. Background
  jobs and some batches start as `ubuntu`, so a page would fire on every one of them;
  [the delivery history](../../archive/claude-agent-user-delivery.md#the-uid-metric-paged-until-2026-10-17)
  has the page that
  was removed.
- **daniel-box sets `claude_code_login_uids: []`,** which removes the caps from `user-1000.slice`.
  The fleet bound on `user.slice` still covers it.

**Issue claims made from the other clone read as held.** `findings.py` judges whether a claim
is live from `git worktree list`, which lists only the reading user's own clone. A claim made
from the other clone therefore read as stale, with the reason `no worktree`, and `claim` or `reap`
released it while its session worked on. `lib/worktree_owner.py` reads the owner from the branch
name. A `worktree-<prefix>+…` branch belongs to the user whose `CLAUDE_WORKTREE_PREFIX` is
`<prefix>`, and a branch with no prefix belongs to the operator. A desktop-app session's
`claude/<name>` branch has no such prefix, so it reads as the operator's. A claim under the other user's
branch reads as held, with the reason `held by another user's clone`. To release a stale claim
from the other clone, run `findings.py reap` or `release` as that clone's user; neither user can
judge the other's worktrees.

A root-owned `/etc/claude-code/managed-settings.json` is deferred. It binds every user on the
host, `renovate-agent` included. Revisit it only for settings that should bind both agents.

## Alert-triggered triage

The operator ruled on 2026-10-15 that the `claude` user handles a monitor alert end to end with
nobody watching. It diagnoses the alert, opens a fix, lands it, restarts what needs
restarting, and leaves a report to read later. The four rulings:

- **Restarts** go through a broker that restarts only listed workloads. It is a root-owned
  `claude-restart@` unit that the agent starts through polkit. It runs `kubectl rollout restart` only, on a list of
  workloads kept in the repo, and it is rate-limited. It cannot scale, delete or change an
  image.
- **Landing** follows the approval floor of `homelab-claude-land@` unchanged. Every file that sets a run's caps
  or identity is on that floor, so the agent cannot raise its own budget unattended.
- **The report** is an HTML page in the triage controller's report tree, served under
  `/a/daniel-box-claude-triage/`. A JSON record in `/var/lib/claude-triage-ctl/state/runs/` sits
  beside it, and a Discord page links the report. It is not a GitHub issue, because the repo is public. The page
  prunes after 30 days, and the record stays.
- **The budget** is 6 runs a day, $3 to diagnose and $25 to fix. One run goes at a time, and a
  storm of monitors going down together gets one run.

`docs/claude/sessions/claude-code-host-units.md` holds the operating contracts for `claude-triage@` and
`homelab-claude-restart@`: scope, identity, mode, authoritative sources, abort valves, evidence
and the next-run review, each tied to its test. This section holds the design, the operator's rulings and the
operator's drills. Where the two overlap, the contract is the one to change.

A timer running as the triage controller is the trigger. It polls Prometheus for alerts that started firing. A webhook into the host was rejected. Host services bind to loopback, so a webhook
would need a non-loopback port, a firewall rule, and a network input that starts Claude.

The build runs in slices, and each slice is exercised before the next starts:

| Slice | Delivers | State |
|---|---|---|
| 1 | `claude-triage@<episode>.service`, one diagnose-only run started by hand | Built, and running on daniel-box; see [The triage run](#the-triage-run) |
| 2 | The polling timer, first in a shadow mode that only logs what it would start | Built, and armed; see [The poller](#the-poller) |
| 3 | The `claude-restart@` broker and its allowlist | Built. The allowlist holds `docs`, and a triage run asks for a restart through its result, which the runner hands to the broker; see [The restart allowlist](#the-restart-allowlist). |
| 4 | A fix phase that opens a PR and lands it through `homelab-claude-land@` | Planned. It needs a visible agent account (#5126). |
| 5 | A weekly summary | Removed: the operator ruled on 2026-12-25 that the Monday Discord message goes. The Kuma alive push it also planned is dropped, because M6 retired Kuma and `ClaudeTriagePollNotReporting` already pages a poller that stopped. |

### The triage run

The `claude-code` host component installs the run. `claude_code_triage_enabled`
switches it on, and it installs only while `claude_code_agent_user_enabled` is also true.

- **Two users, neither of them `claude`** (dotfiles#967's I1, guardrails plan B2).
  `claude-triage-ctl` (uid 906) runs the poller and the runner. It owns the records, the
  reports, the clone the session reads and the session's toolchain, and polkit lets it alone
  start the run, the session and the page. `claude-triage` (uid 907) runs the session. It holds
  no GitHub token and no start right, and it reads the clone, the toolchain and the prompt
  through its group. So no interactive session as `claude` can start a run, plant an episode,
  or change what a run reads. `templates/claude-triage-pins.j2` pins both users and every path.
  `claude-triage-setup`, which the runner runs as root before each run, keeps the controller's
  toolchain, the clone and its venv current while no run holds the lock, and copies the operator's read-only kubeconfig to
  `/etc/claude-triage/kubeconfig` for the session.
- **The unit** `claude-triage@<episode>.service` runs as `claude-triage-ctl`, with the hardening
  the `renovate-agent` unit carries. It reads `<state_dir>/inbox/<episode>.json` and runs
  `files/claude_triage_run.py` under `flock -n`, so one run goes at a time. A busy lock exits
  75. That exit is not a failure, and the episode waits in the inbox.
- **The session runs in its own unit**, `homelab-claude-triage-session.service`
  (guardrails plan B2). The runner writes the framed prompt to the exchange's `in/`,
  starts the unit through `host_lib.start_unit` and waits for it. The unit runs
  `files/claude_triage_session.py`, which feeds the prompt to `claude -p` on stdin, so the
  episode text is on no command line. The script writes the session's JSON result to
  the exchange's `out/` and prints nothing the session said, because a journal line the
  session shaped could raise the next episode. The runner reads the result without following a
  link, up to 1 MiB, and its journal lines carry the episode id and the state only. The record
  and the report keep the session's stop reason.
- **Nothing the session writes reaches a later run** (dotfiles#967's I2, guardrails plan B2-3).
  The session unit mounts a fresh tmpfs over the session's home and over `/tmp`, `/var/tmp`
  and `/dev/shm`, each capped in size, and `ProtectSystem=strict` makes every other path
  read-only. The one disk path the session writes is the exchange's `out/`. Once `claude` exits,
  on its own or at the wall clock, the session script copies the transcript there, cut at
  32 MiB. The runner keeps it as `runs/<episode>.transcript.jsonl` beside the record and then
  deletes `out/`. Nothing resumes the session in place: the operator ruled on 2026-11-14 that
  an unattended session keeps its transcript and loses resume. The unit also caps the
  session's memory and tasks, and turns auto memory off.
- **The session** is `claude -p`. Edit, Write, a landing and a push are denied, and
  `--permission-prompts none` denies anything that would wait on an answer. The session has a
  $3 budget, 60 turns and a 30-minute wall clock, the session unit's `TimeoutStartSec`, and it
  returns a diagnosis in a fixed JSON schema. The runner reads `Result=timeout` as a timed-out
  run. `--settings` loads `/var/lib/homelab-claude-config/current/triage.json`, root-owned:
  the shared guard hooks and the deny floor the Renovate session carries, with the hooks run
  from the controller's toolchain. `homelab-claude-config-render` publishes it from the
  verified dotfiles tag, and the session refuses to start without it.
- **The credential** is the run's own `claude setup-token` token. It is the SOPS key
  `claude_code_triage_claude_oauth_token`, which the session unit loads as a `LoadCredential=`
  file, and the role refuses to install without it. The runner never holds it. The
  interactive login `claude-rc.service` uses can lapse while idle (#4618).
- **The episode text can be hostile.** A monitor message can carry log text anyone wrote. The prompt
  frames it as data. The runner HTML-escapes every field the session returns, because the
  report shares an origin with the operator's own artifacts.
- **Every run leaves a record, a report and a page.** An inconclusive or timed-out run does too.
  The page is `claude-triage-report-alert@<episode>:<state>.service`, which holds the webhook. A
  polkit rule lets the controller start the page, the run and the session unit, in fixed shapes
  only. A run that crashes pages through `OnFailure=homelab-alert@%n.service`.
- **The page says what the run found.** It names the alert, the cause and the suggested fix,
  each cut to a fixed length, and links that episode's report. A run with no diagnosis says so
  and links the report. The report unit reads the run's record as root and builds the link
  from the root-owned config. Each field the session wrote is a code span, so Discord renders
  no link and no mention in it. When the record cannot be read, the page is a plain message
  that gives the report's folder and the record's path.
- **The caps are pinned** as literals in the role's `templates/claude-triage-pins.j2`, which
  every triage template imports, the same way `claude-land-pins.j2` pins the landing settings.
  No inventory value reaches them.

To switch it on, the operator:

1. Runs `claude setup-token` as `claude`, from `sudo machinectl shell claude@ /bin/bash -l`.
1. Stores the token with `secret.py set claude_code_triage_claude_oauth_token` and commits it,
   then runs `secret_rotation.py sync`.
1. Sets `claude_code_triage_enabled: true` in `hosts/daniel-box/vars.yml`, and lets the next
   daniel-box package version install it.

To run a drill (**operator-only**, because only root and the controller may write the inbox or
start a run):

```bash
printf '%s\n' '{"monitor": "Drill", "message": "drill: no real fault"}' \
  | sudo install -o claude-triage-ctl -g claude-triage-ctl -m 0640 /dev/stdin \
    /var/lib/claude-triage-ctl/state/inbox/drill-1.json
sudo systemctl start claude-triage@drill-1
```

The drill writes `/var/lib/claude-triage-ctl/state/runs/drill-1.json`, the transcript beside it,
and `triage-drill-1.html` under `/a/daniel-box-claude-triage/`, and Discord gets the page. To switch triage off, set
`claude_code_triage_enabled: false` and apply. The records stay.

### The poller

`homelab-claude-triage-poll.timer` runs `files/claude_triage_poll.py` as `claude-triage-ctl`
every two minutes.
The code is root-owned under `/opt/claude-triage`, like the runner's.

- **It reads the firing `ALERTS` vector**, without `Watchdog`, shadow and drill alerts, and
  Prometheus's own start time. It has no Kuma source (M6's B-10), because every Kuma pager had
  an `ALERTS` rule. Prometheus publishes its port
  on loopback only on the node it runs on, so the poller tries loopback, then the pinned
  ClusterIP `observability_prometheus_cluster_ip`. A refused connection on loopback is the
  expected answer on the other node, so it logs a line at no priority. Any other loopback
  failure, and any failure on the ClusterIP, logs a warning with its URL.
- **An episode is a fall, not a firing alert.** The first poll records what is already firing
  and starts nothing, so arming never fires on every known alert at once. A key opens an
  episode once it reads down on two consecutive polls, and keeps that episode until it
  recovers.
- **A failed read, or a restarted Prometheus, is unknown, not recovered.** A failed read keeps
  every key as it was, and the alert keys hold for 20 minutes after Prometheus starts, until
  its rules can fire again. Without that hold, every Prometheus restart would read each
  standing alert as a new fall. A `poll-state.json` written by a poller that still had the Kuma
  source holds `kuma:` keys. The first successful poll drops them and opens no episode,
  because nothing can recover them any more.
- **A route table decides which falls open a run.** `poll_routes` in
  `templates/claude-triage-pins.j2` maps an alert name to the profile that runs its episode,
  and each episode carries that `profile`. Triage is the one profile today. A key may also be
  `<alert>:<service>`, which wins over the alert's own key, and the profile `none` opens
  nothing. An alert the table does not name opens nothing. The poller logs each unrouted fall,
  and in `shadow` mode appends it to `shadow.jsonl` with `"skipped": "unrouted"`. The table
  is pinned because widening it raises the runs a day the poller asks for, and a table the
  poller cannot parse routes nothing.

  | Alert | Profile | What fell |
  |---|---|---|
  | `ExtraProbeFailed`, `ExtraProbeFailedCritical` | `triage` | A `blackbox-extra` probe |
  | `IngressProbeFailed`, `IngressProbeFailedCritical` | `triage` | An ingress probe |
  | `K8sDeploymentZeroAvailable` | `triage` | A Deployment with no available replica |
  | `K8sContainerCrashLooping` | `triage` | A crash-looping container |
  | `ScrapeTargetDown` | `triage` | A scrape target |
  | `SystemdUnitsFailed` | `none` | A host unit. A failed triage unit raises it, and `homelab-alert@` already pages the unit |
  | `ClaudeTriageNotDiagnosing` | `none` | Triage itself, which cannot diagnose its own failure |
  | `ScrapeTargetDown:daniel-pi` | `none` | The Pi's scrape targets. They fall together when the Pi runs out of memory, and neither the session nor the restart broker reaches the Pi |
  | `ScrapeTargetFlapping:daniel-pi` | `none` | The Pi's scrape flaps, for the same reason. The operator ruled on it on 2026-12-22 |
  | `CheckFailed`, `CheckNotReporting` | `none` | Any host check. The key holds no check name, so one route would open a run for every check |
  | `HostCheckOverdue:daniel-pi` | `none` | A daniel-pi check's deadman, which falls with every Pi scrape flap |

  The table replaced a `critical` severity floor (#8242). Every down-class alert is a
  `warning`, so from 2026-10-31 to 2026-11-12 the floor logged 168 skipped falls and opened
  nothing for a down service. Replayed through the table, that journal opened 8 episodes, all
  for down falls. From 2026-11-21 to 2026-12-21 the shadow journal logged 56 episodes, and the Pi
  accounts for 26 of them. On 2026-12-10 it was all 13 of the day's episodes, twice the daily cap.
  The table also holds back every `FluxNotReady` and idle-fan-out-slots fall. The 12 critical
  falls the floor had opened, such as
  the etcd restore drill's and `HostReconcileFailed`, open nothing until a route names them.
- **No routed alert counts log text a session can write.** This is invariant I6 of the
  guardrails plan ([dotfiles#967](https://github.com/DanielH2018/dotfiles/issues/967)). A
  session can write a syslog line with any tag, so any rule that counts log lines, whatever it
  filters on, would let it open the next episode.
  `test_no_routed_alert_counts_log_lines_a_session_can_write` in
  `hosts/tests/claude_code/test_claude_triage_alert_inputs.py` runs once per routed alert. It fails when a
  `loki-homelab` rule for the alert counts lines over any stream, or when a Prometheus rule for
  it reads a log-volume series: a count Alloy makes from log lines, or Loki's own
  `loki_distributor_lines_received` or `loki_distributor_bytes_received`. `absent_over_time` is
  the one exemption, because an added line can only keep it from firing. `HostLogErrors`,
  `HostOutOfMemoryKill` and `WorkloadLogErrors` are counting rules, so none can be routed.
- **No routed alert reads a metric a session can send.** The T2 egress fence admits the
  loopback OTLP collector, so each session's telemetry reaches Prometheus. The collector
  forwards any metric name it receives, and `K8sDeploymentZeroAvailable` selects its series by
  name alone. Prometheus therefore keeps only the `claude_code_*` names from the
  `otel-collector` job, and
  `hosts/tests/claude_code/test_claude_triage_alert_inputs.py::test_no_routed_alert_reads_a_series_a_session_can_send_is_clean`
  fails a routed rule that reads one of them.
- **A storm is one run.** More than three routed keys of one profile falling in one poll make
  a single storm episode that lists them all. Unrouted falls never count towards a storm.
- **Two gates defer an episode.** One is a firing `DeployHoldActive`. The other is the mute window
  around the weekly reboot, read from the same `weekly_reboot_*` group vars as the Alertmanager
  mute. A deferred key opens its episode once the gate lifts, if it is still down.
- **The runner holds the daily cap.** A run past six in a UTC day writes a `capped` record and
  page, and starts no session. The cap sits in the runner, because polkit lets the controller
  start a run directly, without the poller.
- **A run that finds nothing is counted.** Each poll publishes the number of newest runs in a row
  that ended without a diagnosis, and `ClaudeTriageNotDiagnosing` fires at three. The units exit 0
  on such a run, so no other alert reports it.

`claude_code_triage_poll_mode` picks what an episode does:

- `off` reads nothing.
- `shadow` logs `would queue <episode>` to the journal and appends the episode to
  `/var/lib/claude-triage-ctl/state/shadow.jsonl`, with each unrouted fall beside them.
- `armed` queues the episode in the inbox. Each poll starts the oldest queued episode when no
  run holds the runner's lock, so episodes run one after another. A queued episode whose run
  the poller already started is not started again: its run crashed and paged. It ships in this
  mode, which the operator approved on 2026-12-21 after a drill named the cause of a real past
  fault for $0.97.

A poller failure pages through `homelab-claude-triage-poll-alert.service`, at most once an
hour.

The mode is a literal in `templates/claude-triage-pins.j2`, on the approval floor. To change it, the
operator approves a PR that sets the literal and its default. Before arming it again after a
spell in `shadow`, read a week of `shadow.jsonl` and drill it on a real past fault.

### The restart allowlist

The `claude-restart@` broker's allowlist excludes every workload that a routed alert
covers. A restart of a listed workload must not be able to open the next triage
episode.

The operator's 2026-11-12 rulings
([dotfiles#967](https://github.com/DanielH2018/dotfiles/issues/967#issuecomment-6836810225))
assumed that only `critical` alerts open an episode. Decision 4 therefore excluded only the
workloads behind a critical probe. That premise no longer holds. `poll_routes` routes
`K8sDeploymentZeroAvailable`, `K8sContainerCrashLooping`, `IngressProbeFailed` and
`ScrapeTargetDown`, which are `warning` alerts that fire for every workload. Only each rule's
`for:` window and the two-poll streak the poller requires would stand between a restart and
a routed episode (#8259).

The allowlist test must derive the exclusion from `poll_routes`, so widening the route
table narrows the allowlist. A key routed to `none` covers
nothing. `K8sDeploymentZeroAvailable` and `K8sContainerCrashLooping` fire for any
Deployment and any container. While the table routes them, the allowlist has to show which
workloads a restart cannot drive into either alert before it lists any workload.

**No workload passes that test for `K8sContainerCrashLooping`.** A new pod that fails to start
restarts more than three times within minutes, whatever the Deployment's strategy. A
one-replica `RollingUpdate` Deployment at the default 25% does pass it for
`K8sDeploymentZeroAvailable` and the probe alerts: 25% of one replica rounds to zero
unavailable, so the old pod serves until the new one is Ready. A `Recreate` Deployment passes
neither, because its pod stops first.

The operator ruled on 2026-11-20 that a listed service is unrouted. The poller routes every
fall whose `service` is on the allowlist to `none`, so the exclusion holds by construction. A
listed workload still pages through Alertmanager, where every Deployment alert in
`k8s-workloads.yaml` pages, and `K8sDeploymentRolloutStalled` and
`K8sDeploymentReplicasUnavailable` are not routes. It never opens a triage episode. The
config hands the poller the listed services as `RESTART_SERVICES`, and the exclusion wins over
any `poll_routes` key. A poll that cannot read that key fails and pages, because an empty list
would route a listed service again. While any service is listed, a fall whose `service` is
`unmapped` opens nothing either: a workload alert carries that label while its mapping series
is missing, so the fall may be the restarted workload's. `WorkloadServiceUnmapped` still pages
a mapping that stays missing. `hosts/tests/claude_code/test_claude_restart_allowlist.py` holds each entry to the
list below, and fails when `poll_routes` names a listed service (#8259).

The allowlist holds `docs`.

An allowlist entry must be:

- a `RollingUpdate` Deployment with at least one replica, not paused, whose effective
  `maxUnavailable` is 0, with a readiness probe on every container, so a failed restart causes
  no outage;
- free of a host port, the host network and a claim, none of which the surge pod could share;
- digest-pinned in every container and init container, so a restart cannot pull different
  code;
- the only workload of its role, of any kind, because the `service` label is the role and
  listing one Deployment takes the whole role out of triage;
- outside the alert plane, where a failed restart removes the thing that reports it. The test
  derives the alert plane from the render
  (`hosts/tests/claude_code/test_claude_restart_allowlist.py:alert_plane`). A role joins it when its
  config sends alerts to Alertmanager, as `observability` and `loki-homelab` do. A role
  joins it when it renders a Service that an Alertmanager receiver names as its host; every
  receiver is outside the cluster. A role also joins it when it owns a scrape job that a rule
  for another service reads, as `blackbox-exporter`, `monitor-bridge` and `node-exporter` do.
  `coredns` is the one member kept by hand, because every pod, Alertmanager included,
  resolves names through it.

### The restart broker

The broker the rulings call `claude-restart@` ships as `homelab-claude-restart@<name>.service`,
because reconcile stops and retires only `homelab-*` units. It runs `files/claude_restart.py`
as root on daniel-box. The instance is its only input, a key of `restart_allowlist` in
`templates/claude-triage-pins.j2`. The contract's *Abort valves* and *Evidence* list what it
refuses and what each run leaves behind.

The restart runs under the field manager `claude-restart`, not kubectl's own. Flux's
`kustomize-controller` takes over the fields of every manager whose name starts with `kubectl`
(`docs/deploy/flux-deploy-plane.md`, *What a takeover strips*), so a restart under kubectl's own
manager would be undone at the next apply and roll the pod a second time.

Besides root, only the triage controller starts the unit. The operator ruled on 2026-11-20
that `claude-triage-ctl` is the caller: the 2026-10-15 ruling names the agent, and the
2026-11-12 rulings then made restarts a T2 right and took every start right from `claude`,
whose interactive sessions read untrusted text and hold no write to a workload.
`templates/50-claude-restart.rules.j2` lets the controller start
`homelab-claude-restart@<name>.service` and nothing else, in the script's name shape. The triage
session user has no start right, so a run asks for a restart through its result, which the
runner reads.

The result's optional `restart` field names one allowlist key, and the prompt lists the keys
from the pins. The runner starts the broker only when the diagnosis has medium or high
confidence and the name is a key of the allowlist the config carries. A request from a
low-confidence diagnosis, or for a name off the list, starts nothing, and the record says
which. The runner waits for the broker inside the run's wall clock, then reads the verdict
line. The broker replaces `/var/lib/claude-restart/verdict` on every start, so the runner
takes the line only when the file changed during its request and the line names the same
workload; otherwise the record reads `verdict=unknown`. The record and the report
carry the verdict. A run's state and its page are unchanged, because the
broker posts every restart to Discord itself.

A caller of the broker can restart each listed Deployment once a day, and three a day in
all. It cannot name a namespace, a kind or a flag, scale or delete anything, change an image,
add an entry, read the admin kubeconfig or mute a page.

To run the drill (**operator-only**, because only root and the controller start the unit):

```bash
sudo systemctl start homelab-claude-restart@docs; cat /var/lib/claude-restart/verdict
```

The first run restarts the `docs` Deployment and reads `verdict=restarted`, with one Discord
post. A second run inside 24 hours reads `verdict=refused cause=rate`, and a name off the
allowlist reads `cause=not-listed`. After the first restart, wait one Flux reconcile and count
the ReplicaSets, which shows whether Flux left the restart alone:

```bash
kubectl -n homelab get replicasets -l app=docs --sort-by=.metadata.creationTimestamp
```

To check who may start it (**operator-only**), start it as the controller and as the agent.
The first is admitted and ends in a verdict. polkit refuses the second:

```bash
sudo -u claude-triage-ctl systemctl start homelab-claude-restart@docs; cat /var/lib/claude-restart/verdict
```

```bash
sudo -u claude systemctl start homelab-claude-restart@docs
```

The contract's *Mode* has the hold file and the switch that takes the broker off.

## A pre-merge dry run

`scripts/validate/cluster_dry_run.py` checks a branch's k8s render against the API server
before it merges, with no secret decrypted. It renders the tags in stub mode, so each secret
renders as its stub. It then runs `kubectl apply --server-side --dry-run=server` as the
`homelab-dryrun` ServiceAccount, and prints one count line and kubectl's errors.

- **`cluster-base` renders the identity** in
  `k8s/roles/cluster-base/builder.py:dryrun_rbac`. Its ClusterRole grants `create` and
  `patch` on the resources `cluster_base_dryrun_resources` lists, and `create` alone on a
  ValidatingAdmissionPolicy. The `DECIDED:` marker on that rule says why a create is safe.
- **A ValidatingAdmissionPolicy denies the identity every request whose `request.dryRun` is
  false**, and every request on a Secret. A server-side dry run returns the merged live object,
  so a Secret would come back with its live keys.
- **The script sends each ValidatingAdmissionPolicy with `kubectl create --dry-run=server`.** The
  API server compiles the policy's CEL and checks its shape on that create, so a policy it would
  refuse fails before the merge. The script swaps the policy's name for a `generateName`
  prefix, so a policy that is already live does not fail as AlreadyExists. Create-time
  validation types `object` as dynamic, so a comparison of an `object` field with a value of
  the wrong type still passes here. A wrong type on a `request` field fails. The commit hook
  and CI catch the `object` case offline instead: `scripts/validate/render_lib/k8s.py` checks
  each policy with `validate_lib/policy_cel_types.py` against the vendored core schemas.
- **The script sends vendored objects without the role's patches.** It reads the files each
  rendered `kustomization.yaml` lists under `resources`, which include a role's `upstream/`
  files (`scripts/validate/cluster_dry_run.py:_resources`). A file under `patches/` holds a
  partial object, so the script leaves it out. A mistake in a patch therefore passes here.
- **The script skips Secrets, RBAC objects and every other admission object.** The count line
  names how many of each it skipped, so the dry run does not check them.
- **An object in a namespace the branch adds fails with `NotFound`.** A dry-run Namespace is
  never created, so the objects inside it have nowhere to go.
- **`--kubeconfig` names the kubeconfig**, by default `~/.kube/dryrun-config`.
  `tests/k8s/rbac/test_dryrun_identity.py` holds the grant to every kind the render emits.

**`claude-agent-setup` writes the agent's kubeconfig** on a host whose
`claude_code_agent_dryrun_enabled` is true, which is daniel-box alone.

- The token is the SOPS key `k3s_dryrun_token`, copied from the `kube-system/homelab-dryrun-token`
  Secret. Daniel-box's `package.yml` declares it as an output that renders to
  `/run/homelab-secrets/claude-agent/dryrun-token`, readable by root only.
- The setup copies the operator's read-only kubeconfig to `/var/lib/claude/.kube/dryrun-config`,
  owned by `claude` with mode `0600`, and puts the dry-run token on its one `token:` line. A
  kubeconfig with no `token:` line, or with more than one, fails the run.
- A rotated token reruns the setup, because the output names `homelab-claude-agent.service` as a
  dependent.
- To rotate the token, the operator copies it again with `secret.py set k3s_dryrun_token`
  (**operator-only**). Reading the Secret needs the admin
  kubeconfig, because the read-only identity cannot read Secrets.
- The setup removes the file when the toggle is false, and when the token or the read-only
  kubeconfig is missing, so the agent never keeps a copy of a token the host no longer renders.

## The operator's dotfiles

The agent takes the operator's dotfiles through chezmoi, with the dotfiles repo's `agent` flag on.
This replaced a hand-picked subset of the operator's config (the user `CLAUDE.md`, the output
style, the rules, the skills and the `env` block of `settings.json`). An audit found that the
subset left the agent with fewer safeguards than the operator: none of the operator's 32 user
hooks, 6 of the 37 top-level settings keys, and none of the user agents, commands or CLIs its
imported `CLAUDE.md` names (#4193, #4194, #4195). Each new operator tool reached the agent only
when someone remembered to copy it.

The dotfiles decide what an agent does not get (DanielH2018/dotfiles#809). Under the flag, they
leave alone what the `claude-code` component owns for the agent: its login profile, git identity and signers, ssh,
and its own `CLAUDE.md`. They render the user `CLAUDE.md` to `~/.claude/operator/CLAUDE.md`
instead, which the agent's own file imports. They also skip the scripts that need sudo or a
terminal, the uv and prek install that `homelab-tools` pins, and daniel-box's once-per-host timers. The
rendered `settings.json` drops `SUDO_ASKPASS`, names the `<host>-<user>` artifacts path and
labels telemetry `process.owner=<user>`. Every guard hook stays. `chezmoi-guard` and
`serve-artifacts` are off: the agent's source is a clone it only pulls, and the artifact port is
the operator's.

`claude-agent-setup` clones the source, `homelab-claude-dotfiles-sync.timer` applies it, and
`claude_code_agent_dotfiles` switches it. The steps:

1. Copy the operator's pinned chezmoi.
1. Seed the three prompt answers.
1. Clone the dotfiles as the agent's chezmoi source.
1. Run `files/claude-dotfiles-sync.sh` every 15 minutes from the timer, since a dotfiles merge
   ships no host package version here.

The script has two guards:

- It refuses a source that does not render `is-agent` as true. Applied anyway, such a source
  would write the operator's `.gitconfig` over the agent's identity. The refusal is not fatal
  to the apply, so a host can switch the flag on before the dotfiles change lands.
- It applies in two passes, every directory but `~/.claude` and `~/.config/gh` and then
  everything but directories. The first pass is non-recursive. chezmoi applies a directory
  target's whole tree below it, so applying `~/.config` reopened `~/.config/gh` to `0755`.
  The source names the directory `private_dot_claude`, and a plain apply sets its mode to 0700. That would cut the operator off from the agent's memory store and artifacts, which
  `claude-agent-setup` opens at 0710 for the operator's group.

**What the agent loses:** root ownership of its copied config. The subset was root-owned, which
stopped an injected session from editing it in place. chezmoi writes as the agent, so the agent
owns the files, and an edit lasts until the next sync, at most 15 minutes. The root ownership
never stopped a rename of the whole directory, so the gap it closed was narrow. The hooks come
from the dotfiles repo, where claudemachineacct1 can merge its own PRs. They guard against mistakes,
not against a hostile session, as the copied skills already did.

## More than one agent

The host packages build one agent, `claude`. The `claude-code` host component's
`claude-agent-setup`, its GitHub token output and its clone and dotfiles sync units all read
the `claude_code_agent_*` scalars, so they serve that one user. The `claude_code_agents` list
and its checking filter served the emptied `claude_code` role and went with it.

A further agent's account is two entries:

1. A `users:` entry in the host's `package.yml`, with the uid the host gives it. The users
   arm creates the account.
1. The same name and its clone directory in `worktree_holders_agents_by_host` in
   `hosts/components/worktree-holders/component.yml`, so the worktree holder scan answers
   it. `hosts/tests/repo_crons/test_worktree_holders_install.py` fails while a host's
   `users:` names an agent its list does not.

Everything that gives the account an identity is still the primary's alone: the setup script,
the token, the signing key, the clone and the syncs. A second agent that opens PRs therefore
needs the component to render those per user first. That is its own change. It has to keep
the rule the old filter enforced: a further agent never inherits the primary's GitHub login,
id or token, so it cannot push as `claudemachineacct1` by omission. No two agents may share a
name, home or worktree prefix either.

Only the primary agent gets the lander, the peer ssh login, the homelab-ui browser and login,
the artifacts mount and the memory seed. Each of those is a host-wide object named after
`claude` or a single Authelia account, and the lander is on the approval floor, so widening any
of them is its own change.

Outside the repo, each further agent needs:

1. Its own GitHub machine account, made a write collaborator.
1. Its classic `public_repo` token, stored with `secret.py set`.
1. `refs/heads/worktree-<prefix>+**` in the "agent branch fence" ruleset's excludes, and
   the same pattern in `github-ruleset-drift.sh`'s declaration. A ruleset cannot tell two bot
   accounts apart, so each can push to the other's prefix. The primary agent's lander lands
   only `worktree-claude+` branches, so it never lands another agent's work.
1. One login as the agent, with `sudo machinectl shell <name>@ /bin/bash -l`, to run
   `/login`.
1. Its signing key's `.pub` added to its account as a Signing Key.

To retire one, delete its `users:` entry and its worktree holder entry in the same change. The
users arm expires the account, and the holder scan refuses its uid at the next apply.

## Checking and rolling back

Each part has a check that proves it works and a switch that turns it back off. Only the
operator can log in as `claude`, so only the operator can run the checks that start there.

| Part | Check | Rollback |
|---|---|---|
| Entering as `claude` (slice 1) | As `claude`, `id` lists none of the denied groups, `ls /home/ubuntu` is refused, `sudo -n true` fails, `kubectl get pods -A` works and `uv run pytest` passes. `prek --version` runs, and `~/server/.git/hooks/pre-commit` names `/var/lib/claude/.local/bin/prek`. | Turn `claude_code_agent_user_enabled` off. That locks the account and stops its units. It keeps the home, which holds the agent's clone and any unpushed work. |
| GitHub identity (slice 2) | As `claude`, a commit shows a good signature locally and `verified: true` on GitHub. A push to a `worktree-claude+` branch is accepted, and the PR is authored by `claudemachineacct1`. The merge is refused at once by the CI gate, the branch fence and, until its deletion on 2026-10-11, the review gate. A push to a branch outside the prefix is refused with `Cannot create ref due to creations being restricted`. | Delete the branch fence, and revoke the token. |
| Landing (slice 3) | A session as `claude` runs `land.sh --pr <n> --arm-merge --await-merge --detach && cc-wait land <n>` on three PRs. A deployable change ends in `VERDICT: settled` and the verdict file in `/var/lib/homelab-claude-land/<n>.verdict` ends with the same line. An approval-list path, a gate-imported module or an import shape such as a symlink refuses with `need the operator's approval: <path>`. After the operator approves the head, the lander logs `merged directly at the checked head`. | `claude_code_lander_enabled: false` in a host's vars removes the polkit rule and the unit there. `claude` still opens PRs, and the operator lands them. |
| Phone host (slice 4) | From the phone, a session prints `id` (it must show `claude`), names the entries in the copied `MEMORY.md`, and writes an artifact and a new memory file. The artifact renders under `/a/daniel-box-claude/`, which proves the artifacts pod can traverse to the file. As `ubuntu`, `cat` of both new files succeeds. A permission error on the memory file means Claude Code created it `0600`, which `UMask=0027` cannot widen, so file a finding with `findings.py open`. `journalctl -u claude-memory-sync` shows a run that copied the file to daniel-server. | `claude_code_user: ubuntu`. A `User=` change restarts the host and drops its live sessions. |
| Fan-out agent and homelab-ui (slice 5) | As `claude` on daniel-box, `uv run python scripts/dev/fanout.py place read` prints a reading for both hosts, each with `signing=ok`. As `ubuntu`, the same command prints a `claude@<host>` line with `signing=ok` for each host in `AGENT_HOSTS`. For the homelab-ui login alone, `uv run python scripts/diagnostics/ui_login.py && uv run python scripts/diagnostics/ui_login.py --verify homepage` succeeds, and homelab-ui renders a service page. | Taking a host out of `scripts/dev/fanout_lib/account.py:AGENT_HOSTS` sends its batches back to the operator's account. `claude_agent_ssh_login_enabled: false` in daniel-server's host_vars removes daniel-box's agent key. `claude_code_agent_user_enabled: false` there also expires the account and stops its linger. `claude_code_agent_homelab_ui_enabled: false` removes the browser, and deleting the `claude-agent` block from the authelia role revokes the login. |
| Sessions as `claude` (slice 6) | Starting `claude` as `ubuntu` shows up as `claude_uid_processes{uid="1000"}` within one 30-second timer interval. | Delete the two lines in daniel-box's host_vars. `claude_code_login_uids` returns to uid 1000, and an empty `claude_code_watch_uids` stops the series. |
| rootq socket | After `claude-rc.service` restarts, in a session as `claude` on each host: `rootq-socket nft` prints the host's ruleset (several chains, not an empty one), `rootq-socket cat /etc/shadow` and `rootq-socket cat /etc/netplan/../shadow` exit 2, and `id` lists `homelab-rootq`. As `ubuntu`, `rootq nft` still works through sudo. | Removing the four `homelab-rootq` socket entries from `hosts/components/claude-code/component.yml` removes the socket, its units, the helper and the client from the next package version. The operator's `rootq` stays. |
| Pre-merge dry run (slice 7) | As `claude`, `uv run python scripts/validate/cluster_dry_run.py --role cluster-base` exits 0 and prints its count line. With the dry-run kubeconfig, `kubectl --kubeconfig ~/.kube/dryrun-config -n homelab create configmap dryrun-probe` is denied by the `homelab-dryrun` policy, and the same command with `--dry-run=server` succeeds. | Set `claude_code_agent_dryrun_enabled: false` in `hosts/daniel-box/vars.yml` to take the dry run away from the agent: the next package version drops the token, and its setup run removes `/var/lib/claude/.kube/dryrun-config`. To retire the identity, revert `dryrun_rbac` in `k8s/roles/cluster-base/builder.py`, then delete its live objects (**operator-only**: `cluster-base` never prunes). Deleting only the token Secret rotates the token, because Flux re-applies it. |
| dotfiles | A scratch run of the sync script as `claude` against the dotfiles branch applies the agent variant, leaves `~/.claude` at the mode it started with and keeps a pre-existing `.profile` and `.gitconfig`. The rendered `settings.json` carries every guard hook with `SUDO_ASKPASS` unset, `CLAUDE_ARTIFACTS_HOST=daniel-box-claude` and `OTEL_RESOURCE_ATTRIBUTES=process.owner=claude`. A second run is a no-op with an empty `chezmoi diff`. A source that predates the flag makes the script exit 1 and apply nothing. | Set `claude_code_agent_dotfiles: false` in that host's `host_vars`; the default is true. The next package version there drops the timer and its units. |

## What the `claude` user cannot do

| Capability | Why | Where it goes instead |
|---|---|---|
| The `probe.py` subcommands that read a credential from SOPS: `arr`, `qbit`, `ha`, `ha-state` and `b2-longhorn`, plus `postflight.py` and `ui_login.py` | `core.sops_extract` decrypts the credential, and the agent has no age key. The failure says so and exits 75. | The operator. `probe.py health` reads no SOPS value and works for the agent. The domain and the B2 bucket come from inventory, so `b2-longhorn --dry-run` works for the agent too. |
| `sudo` | No sudo rights and no `SUDO_ASKPASS` helper | The operator, or a host package after a merge |
| Adding or rotating a secret | `sops` needs the data key to write a value | The operator. Key names stay readable, because SOPS encrypts values only. |
| ssh as `ubuntu` to the peers | That shell has sudo | The operator. The agent reaches daniel-server as its own `claude` agent user, for fan-out only ([The fan-out agent on daniel-server](#the-fan-out-agent-on-daniel-server)). The Pi has no agent login, because the one `probe.py` ssh path needs its `docker` group. |
| The `adm` group's logs | The agent belongs to `systemd-journal` only, not `adm` | The journal through `systemd-journal`, and the verdict files from the lander for landing |
| Edits to `.github/workflows/` | The token has no `workflow` scope | The operator, or Renovate's own app |

## The decision: a visible trail, not a merge gate

The operator decided on 2026-10-04. `claude` self-merges through the lander, as the root
`CLAUDE.md` expects of every session. The operator's approval is required only on the approval
list above, the paths that widen the agent's own authority. The re-check in the lander enforces that
gate and merges pinned to the head SHA it checked.

The rejected alternative was a human approval on every merge. Merged code deploys, so the
agent's uid does not bound what a merged change can do, and only a review of every merge would.
That gate would end unattended landing, including phone sessions that merge and deploy on their
own. The operator judged a trail of signed PRs by a distinct identity, CI runs and lander records
to be enough.

**How to apply:** a change to this design never gives `claude` the age key, because SOPS holds
the become password, and never gives it the operator's `gh` token.

## Alternatives rejected for the uid split itself

| Option | Why not |
|---|---|
| Stay as `ubuntu` and enable `/sandbox` | The sandbox covers Bash only. Read, Edit, hooks and MCP servers run with the session's full access. It can be layered on later; it does not replace a uid boundary. |
| A container or VM | The agent's work is host introspection: `journalctl`, the cgroup filesystem, `systemctl show`, `/run/lock`, `kubectl`. Bind-mounting those back in erodes the boundary at a higher maintenance cost. |
| Share the primary checkout through group permissions | git checks the owner uid, not the group. A shared `.git/config` lets either user run code as the other. |
| Give `claude` its own age recipient | SOPS holds the become password, so the key is root. |
| A `claude` user holding the operator's `gh` token | The operator cannot approve their own PRs, so no approval gate could bind that token. |

## What this page leaves out

The plan artifact also holds a per-path inventory of what a session reaches as `ubuntu`. This
page publishes the reasoning built on it, in [Why a separate user](#why-a-separate-user). The
inventory stays private, because the repo is public and the inventory describes the `ubuntu`
account as it still is. Most of its rows describe that account itself, which keeps every one
of them, and daniel-server still runs Claude as `ubuntu`. The operator decided on 2026-10-09 to keep it private rather than
publish it (#3685).

The durable home of the inventory is the operator's break-glass kit in the password manager,
which holds a copy of `~/.claude/artifacts/pinned/claude-unix-user-plan_2026-10-04.html`. The
pinned copy on daniel-box is a convenience only: `prune-artifacts.sh` skips `pinned/`, but
nothing backs it up.
