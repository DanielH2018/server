---
id: "0029"
title: Each Host Has Its Own Package
status: Accepted
date: 2026-11-12
governs:
  - "hosts/lib/tests/reconcile/test_reconcile_size_census.py#raising CEILING is an operator ruling"
---

# Each Host Has Its Own Package

## Status

Accepted on 2026-11-12. The operator approved this record and ruled that
[This Docs Site](0001-mkdocs-site-with-generated-reference.md), [Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md), [One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md) and [daniel-pi on Docker](0013-daniel-pi-stays-on-docker.md) each carry an "Amended by this record" note
(*Amendments* below). From the post-migration audit, also on 2026-11-12
([#8178](https://github.com/DanielH2018/server/issues/8178)), the operator added [A Deploy Waits for Healthy Pods](0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md),
[What the Host Package Builder Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md) and [The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) to that list.

This record supersedes [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) and
the bring-up sections of the setup roles' `CLAUDE.md` files.

## Context

Until the host slices, Ansible configured every host. Three bring-up playbooks
(`initial_setup.yml`, `bootstrap.yml` and `k3s-bringup.yml`) applied the setup roles under
`ansible/roles/setup/` and `ansible/roles/containers/`. The GitOps deployer re-applied
daniel-box's and daniel-server's setup plane from master on every tick, and daniel-pi took
its setup plays over SSH with `-e target=daniel-pi`.

That model had four costs that the
[target-architecture design](../archive/design.md) names under its host plane:

- A role declared only what should exist. Removing a file or a unit needed an absent arm
  that someone remembered to write, and a missing one left the old state in place.
- No host recorded which commit it had applied.
- A play could run on the wrong machine. Both cluster nodes used `connection=local`, so
  `-e target=<host>` selected that host's variables and ran on the controller.
- A killed controller left a held `dpkg` lock on the Pi.

The design weighed these alternatives and rejected them:

- agent-based tools (Salt, Puppet, Chef), which do not fit a 456 MB Pi;
- `pyinfra`'s push mode, which keeps the push model and its wrong-machine failure;
- `sysext`, because a read-only `/usr` and `/etc` break apt and k3s;
- `bootc`, which is a demo on Ubuntu, and Ubuntu Core, which takes only snaps;
- chezmoi for the host plane, and `doco-cd` or `Komodo` for the Pi's Compose project.

ansible-pull was the runner-up. It would have kept the roles and changed only who triggers
them. The plan made it the fallback if H3's `Depends` test failed, or if reconcile crossed
its line ceiling. The `Depends` test passed on the Pi on 2026-10-16,
and the reconcile-size census holds reconcile under its ceiling.

## Decision

Each host is configured by three Debian packages: `homelab-<hostname>`, `homelab-updater`
and `homelab-tools`. homelab-render renders each host's package tree from the repository,
and `nfpm` builds it. The LAN builder on daniel-box builds a commit on `origin/master`'s
first-parent chain with a green CI verdict
([What the Host Package Builder Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md)), signs the apt
repository and publishes it. Each host's `homelab-updater` timer installs its own package,
so a host pulls only what is addressed to it. `dpkg` removes a file the package stops
shipping. Four reconcilers in `homelab-reconcile` own the state `dpkg` cannot: `ufw`, libvirt,
users, and the line arm for a file that a maintainer script generates or that another
package owns as a conffile.

`hosts/bootstrap-host.sh` replaces the three bring-up playbooks, so a first install and
every later update share one code path. system-upgrade-controller upgrades k3s
([How k3s Is Upgraded and Restarted](0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md)). The operator's
user-level tooling is configured by chezmoi. ansible-core, its collections, every playbook
and every setup role are deleted, and the GitOps deployer is retired.

## Decisions recorded with it

Slice H7 assigned these narrower decisions to this record.

### The design counts four reconcilers, not three

The design named `ufw`, libvirt and users. H7 added the line arm, because it is the only
mechanism that fits a file a maintainer script generates, or a conffile another package
owns. A divert was the alternative. It does not stop a maintainer script from rewriting an
unowned file, and on a conffile a divert broke upgrades and rollback, so no
package ships one.

### Reconcile carries a line ceiling, and crossing it is design

The host plane added a second mechanism beside `dpkg`. The design's *Open questions* asks
whether that mechanism stays small enough to justify itself, and the ceiling is the
trigger. The ceiling is (B + 720) × 1.3, rounded up to the next 50:

- B is the source line count of `hosts/lib/homelab-reconcile` at H3.2b's merge commit,
  because H3.2b stated no size;
- 720 is the growth the slices stated, H4.1b and H4.3b1's `udev` arm in H4 and H7.2a to
  H7.2d in H7;
- the 30% is headroom for fixes inside that stated scope, not room for another arm.

`hosts/lib/tests/reconcile/test_reconcile_size_census.py` holds B, the stated growth and the
constant, and checks that the constant equals the formula. A PR that crosses the ceiling
fails the census. Raising the constant is an operator ruling. In the crossing PR, the
operator rules whether to cut reconcile, to raise the ceiling here with a reason, or to
switch the host plan to ansible-pull.

On 2026-11-14 the operator raised the ceiling from 1,400 to 1,450 source lines. The reason
is #8651: batching the `dpkg -S` and `systemctl show` reads in reconcile removes about 800
commands from every reconcile run, and costs 26 source lines. The census holds the raise as
`RULED_RAISE`, added to the formula above.

On 2026-11-19 the operator raised the ceiling from 1,450 to 1,500 source lines. The reason
is #9263: reconcile parses its manifest into typed records, so a tagged union of legacy
entry kinds, not the keys an entry happens to carry, decides what step 4 retires. The
records cost about 50 source lines. The ruling is #9333, and `RULED_RAISE` holds both
raises.

### `homelab-checkout-sync` keeps the CI gate and does not read `DEPLOY_HOLD`

The deployer's timer fast-forwarded the primary checkout on daniel-box. After it retired,
`homelab-checkout-sync` in `homelab-daniel-box` does that job. It keeps the deployer's CI
ancestor walk and merges only a commit whose CI verdict is green. It refuses an empty set
of required CI contexts, a dirty tree, the wrong branch, a missing token and a `HEAD` that
is not an ancestor of the fetched tip.

It does not read `DEPLOY_HOLD`. That hold stops cluster promotion, and `promote` already
resets `prod`. The checkout's readers publish docs and rotate secrets, and a cluster hold
makes neither unsafe. The deployer read a hold because it applied what it merged.
checkout-sync applies nothing. The contract is in
`hosts/components/checkout-sync/component.yml`.

### The k3s agent keeps the server token

No host gets an agent-scoped token, for three reasons:

- No k3s document describes an already-joined agent switching to an agent-scoped token, so
  the switch would need an operator-attended window and an untested rollback.
- The server token would still join agents, so an agent token in SOPS would add a
  credential without removing one.
- The rebuild path already has the operator present to supply the token from
  `docs/recovery/break-glass.md` item 2.

The token stays out of band, in the agent installer's env file. A later slice may still add
an agent token, inside an operator-attended window, with the env file as its rollback.

## What remains of the old model

### The primary checkout on daniel-box

`homelab-checkout-sync` keeps a git checkout on daniel-box current on a timer, under the
tree lock, with a dirty-tree refusal and the CI ancestor walk. The checkout-reading crons
run from it. This is a host whose behaviour depends on mutable working-tree state, the
pillar review's failure class E, and H7 keeps it on purpose.

The recommendation is a later slice. It runs the checkout-reading crons from a package or an
image built at the applied commit. A cron that commits, such as docs-refresh, keeps a
private clone under its own state directory instead of the operator's checkout.
checkout-sync, its lock, its refusal and its walk then retire. Whether that slice runs is
an **operator-only** ruling.

### The `ansible/` directory name

The keep-list leaves `secrets/`, `inventory/`, `scripts/renderer/template_filters/`,
`k8s/templates/`, `tests/`, `secrets/secret_rotation.yml`, and each k8s role's
`templates/`, `defaults/` and `files/` under `ansible/`. A reader of that tree looks for
playbooks that no longer exist.

The follow-on is one move PR that renames the tree to a neutral root the operator picks
(**operator-only**). It uses `git mv` only, and changes every path constant through
`scripts/lib/repo_paths.py`. The same PR moves `secrets/.sops.yaml` beside `vars/`, because
SOPS searches upward from the file. It also updates `.gitleaks.toml`, the Renovate rules,
the prek hooks and the CI path filters. It runs when no other slice has a branch open,
because every open branch conflicts with it.

## Consequences

- **A merged host change reaches its host without a hand run.** The updater installs the
  next published version. A change that republishes several hosts reaches a canary host
  first.
- **A failing `postinst` wedges every apt run on that host,** unattended-upgrades included.
  The updater holds the host. A newer host package ends the hold when it reconciles, and is
  tried once. Every other way out needs root, so it is operator-only.
  `docs/deploy/host-packages.md` has the procedure.
- **The signing key is root-equivalent on every host,** so only the LAN builder holds it.
  A compromised merge path reaches every host, the Pi included, as [What the Host Package Builder Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md) records.
- **A hand edit to a shipped file is reverted on the next version.** `dpkg --verify`
  reports it in between.
- **The setup roles' bring-up sections are superseded.** `docs/deploy/host-packages.md` and
  `ansible/README.md` hold the bring-up procedure. The deployer's role doc is archived as
  `docs/archive/gitops-deploy-role.md`, and the deleted roles' docs stay in git history.
- **Reversing this decision is a rewrite.** The setup roles are deleted, not parked. A
  return to Ansible means recovering them from history before H7.55 and re-deriving every
  move since.

## Amendments

The operator ruled on 2026-11-12 that seven records gain an "Amended by this record" note in
their *Status*, and that this record supersedes [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md). Each decision text is unchanged.
Each note names which of slices H7.53 to H7.57 removed the statements it marks as history.

- **[This Docs Site](0001-mkdocs-site-with-generated-reference.md).** Its title says the
  reference pages are generated from the Ansible tree. The generators under `scripts/docs/`
  read the setup roles until H7.18a. Since H7.18a they read `hosts/*/package.yml`, the
  component units and the timers, and no playbook or setup role is left to read. The
  decision, a MkDocs site with generated reference pages, stands, and the title stays as the
  record's name.
- **[Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md).** Its decision says the
  `community.sops.sops_decrypt` lookup decrypts values at deploy time. ansible-core and the
  collections are gone, so no deploy-time lookup remains. [The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md) already records the two
  readers that replaced it: the cluster decrypts its own file with its own key, and a host
  decrypts its own per-host file with its own key. `secrets.yml` stays the encrypted source
  of record.
- **[One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md).** The decision stands:
  `scripts/lib/tree_lock.py` still guards the tree lock. `deploy.sh` and
  `gitops-deploy.service` are no longer holders: H7.52 retired the deployer's timer, and
  H7.53 deleted `deploy.sh` and the deployer's code. `homelab-checkout-sync` and the crons
  that write the tree (docs-refresh and eval-run) still take the tree lock. Since 2026-11-20
  neither cron takes it: each commits in its own worktree, and the [One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md) record's amendment names
  the one holder left.
- **[A Deploy Waits for Healthy Pods](0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md).** Its two gates
  describe the Ansible deploy path, and its [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) amendment says `deploy.sh` refuses a
  k8s tag. H7.53 deleted `deploy.sh`, H7.55 deleted `ansible/deploy.yml`, and H7.56 removed
  ansible-core, so no Ansible path remains. The soak Job and `promote.py verify` gate every
  k8s deploy, and the rationale stands.
- **[daniel-pi on Docker](0013-daniel-pi-stays-on-docker.md).** Its 2026-10-28 amendment says
  "`-e target=daniel-pi` stays for the setup plays." The setup plays are deleted. The Pi's
  setup plane ships in `homelab-daniel-pi`, and `homelab-docker-engine.service` moves the
  Docker engine. Nothing reaches the Pi over SSH with `-e target=daniel-pi`.
- **[What the Host Package Builder Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md).** It cites
  the GitOps deployer as the anchor's precedent and the `homelab_builder` role as the path to
  the signing key. H7.53 deleted the deployer, and H7.55 deleted the role. The anchor stands,
  and `homelab-checkout-sync` and the builder's own package take those places.
- **[The Cluster Decrypts Its Own Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md).** It cites
  `ansible/roles/setup/sops_setup/CLAUDE.md` for the recipient runbook, which H7.55 deleted.
  The header of `secrets/.sops.yaml` and `docs/deploy/secret-rotation.md` carry the runbook. Both
  decryption decisions stand.

### The record on separate locks is superseded

[Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) decided how long
`deploy.sh` held the tree lock and which per-service locks a deploy took. H7.53 deleted
`deploy.sh`, its snapshot step and the deployer's lock code, and H7.55 deleted the
playbooks, so nothing it decides has a subject. Its tree-lock half stands, through [One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md).
No ADR uses a "Retired" status, so this record supersedes it.

## Governs

The census marker in `hosts/lib/tests/reconcile/test_reconcile_size_census.py` opens "raising CEILING
is an operator ruling" and cites this record. `governs:` names it by that text, so an edit
above it moves nothing.
