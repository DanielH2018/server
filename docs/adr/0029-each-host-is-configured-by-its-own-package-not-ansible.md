---
id: "0029"
title: Each Host Has Its Own Package
status: Accepted
date: 2026-11-12
governs:
  - "hosts/lib/tests/reconcile/test_reconcile_size_census.py#raising CEILING is an operator ruling"
---

# Each Host Has Its Own Package

Each host is configured by three Debian packages built from this repo, and it installs them itself
on a timer. Ansible and the old GitOps deployer are gone. This is in force today.
`docs/deploy/host-packages.md` holds the procedures.

## Status

Accepted on 2026-11-12. It supersedes [Separate Locks for the Tree and Each
Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) and the bring-up sections of the
setup roles' `CLAUDE.md` files.

## What changed since

- `homelab-checkout-sync` runs on daniel-server too and keeps that host's checkout current.

## Context

Before this record, Ansible configured every host. Bring-up playbooks applied the setup roles, and a
deployer on daniel-box and daniel-server re-applied them from master. daniel-pi0 was set up over SSH.

That model had four costs:

- A role declared only what should exist. Removing a file or a unit needed an extra task that
  someone remembered to write, and a missing one left the old state in place.
- No host recorded which commit it had applied.
- A play could run on the wrong machine. `-e target=<host>` selected that host's variables and ran
  on the controller.
- A killed controller left a held `dpkg` lock on the Pi.

The [target-architecture design](../archive/design.md) rejected these alternatives:

- agent-based tools (Salt, Puppet, Chef), which do not fit a 456 MB Pi;
- `pyinfra`'s push mode, which keeps the push model and its wrong-machine failure;
- `sysext`, because a read-only `/usr` and `/etc` break apt and k3s;
- `bootc`, which is a demo on Ubuntu, and Ubuntu Core, which takes only snaps;
- chezmoi for the host plane, and `doco-cd` or `Komodo` for the Pi.

ansible-pull was the runner-up. It would have kept the roles and changed only who triggers them.

## Decision

Each host is configured by three Debian packages: `homelab-<hostname>`, `homelab-updater` and
`homelab-tools`. homelab-render renders each host's package tree from the repository, and `nfpm`
builds it. The LAN builder on daniel-box builds a commit on `origin/master`'s first-parent chain
with a green CI verdict ([What the Host Package Builder
Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md)), signs the apt repository and
publishes it. Each host's `homelab-updater` timer installs its own package, so a host pulls only
what is addressed to it. `dpkg` removes a file the package stops shipping. Three reconcilers in
`homelab-reconcile` own the state `dpkg` cannot: `ufw`, users, and the line arm for a file that a
maintainer script generates or that another package owns as a conffile.

`hosts/bootstrap-host.sh` replaces the three bring-up playbooks, so a first install and every later
update share one code path. system-upgrade-controller upgrades k3s ([How k3s Is Upgraded and
Restarted](0025-suc-upgrades-k3s-and-homelab-k3s-restart-restarts-it.md)). The operator's user-level
tooling is configured by chezmoi. ansible-core, its collections, every playbook and every setup role
are deleted, and the GitOps deployer is retired.

## Decisions recorded with it

These narrower decisions belong to this record.

### The line arm is a reconciler the design did not name

The design named `ufw`, libvirt and users. The libvirt arm went on 2026-12-31, because the etcd
restore drill was its only user and defines its own network. This record adds the line arm, because it is the only
mechanism that fits a file a maintainer script generates, or a conffile another package owns. A
divert was the alternative. It does not stop a maintainer script from rewriting an unowned file, and
on a conffile a divert broke upgrades and rollback, so no package ships one.

### Reconcile carries a line ceiling, and crossing it is design

The host packages add a second mechanism beside `dpkg`. The line ceiling is the check that it stays
small enough to justify itself. The ceiling is (B + 720) × 1.3, rounded up to the next 50:

- B is the source line count of `hosts/lib/homelab-reconcile` when the ceiling was set;
- 720 is the growth the plan had already stated;
- the 30% is headroom for fixes inside that stated scope, not room for another reconciler.

`hosts/lib/tests/reconcile/test_reconcile_size_census.py` holds B, the stated growth and the
constant, and checks that the constant equals the formula. A PR that crosses the ceiling fails the
census. Raising the constant is an operator ruling. In the crossing PR, the operator rules whether
to cut reconcile, to raise the ceiling here with a reason, or to switch the host plan to
ansible-pull.

The operator has raised the ceiling twice. The census holds both raises as `RULED_RAISE`, added to
the formula.

| Date | Ceiling | Reason |
|---|---|---|
| 2026-11-14 | 1,400 to 1,450 | Batched `dpkg -S` and `systemctl show` reads remove about 800 commands a run |
| 2026-11-19 | 1,450 to 1,500 | Reconcile parses its manifest into typed records |

### `homelab-checkout-sync` keeps the CI gate and does not read `DEPLOY_HOLD`

`homelab-checkout-sync` in `homelab-daniel-box` fast-forwards the primary checkout on daniel-box. It
merges only a commit whose CI verdict is green. It refuses an empty set of required CI contexts, a
dirty tree, the wrong branch, a missing token and a `HEAD` that is not an ancestor of the fetched
tip.

It does not read `DEPLOY_HOLD`. That hold stops cluster promotion, and `promote` already resets
`prod`. The checkout's readers publish docs and rotate secrets, and a cluster hold makes neither
unsafe. checkout-sync applies nothing. The contract is in
`hosts/components/checkout-sync/component.yml`.

### The k3s agent keeps the server token

No host gets an agent-scoped token, for three reasons:

- No k3s document describes an already-joined agent switching to an agent-scoped token, so the
  switch would need an operator-attended window and an untested rollback.
- The server token would still join agents, so an agent token in SOPS would add a credential without
  removing one.
- The rebuild path already has the operator present to supply the token from
  `docs/recovery/break-glass.md` item 2.

The token stays out of band, in the agent installer's env file. A later change may still add an
agent token, inside an operator-attended window, with the env file as its rollback.

## What remains of the old model

### The primary checkout on daniel-box

`homelab-checkout-sync` keeps a git checkout on daniel-box current on a timer, under the tree lock,
with a dirty-tree refusal and the CI check. The crons that read the checkout run from it. This
host's behaviour therefore depends on a working tree that changes, and the record keeps that on
purpose.

The recommended later step runs those crons from a package or an image built at the applied commit.
A cron that commits, such as docs-refresh, keeps a private clone under its own state directory.
checkout-sync then retires. Whether that happens is an **operator-only** ruling.

## Consequences

- **A merged host change reaches its host without a hand run.** The updater installs the next
  published version. A change that republishes several hosts reaches a canary host first.
- **A failing `postinst` wedges every apt run on that host,** unattended-upgrades included. The
  updater holds the host. A newer host package ends the hold when it reconciles, and is tried once.
  Every other way out needs root, so it is operator-only. `docs/deploy/host-packages.md` has the
  procedure.
- **The signing key is root-equivalent on every host,** so only the LAN builder holds it. A
  compromised merge path reaches every host, the Pi included, as [What the Host Package Builder
  Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md) records.
- **A hand edit to a shipped file is reverted on the next version.** `dpkg --verify` reports it in
  between.
- **The setup roles' bring-up sections are superseded.** `docs/deploy/host-packages.md` holds the
  bring-up procedure.
- **Reversing this decision is a rewrite.** The setup roles are deleted, not parked. A return to
  Ansible means recovering them from git history and re-deriving every move since.

## Amendments

The operator ruled on 2026-11-12 that other records note what this one made untrue. Each decision
stands.

- [This Docs Site](0001-mkdocs-site-with-generated-reference.md): the reference pages are generated
  from the host packages and units, not from an Ansible tree.
- [Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md): no deploy-time Ansible
  lookup decrypts anything.
- [One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md):
  `scripts/lib/tree_lock.py` still guards the lock. `deploy.sh` and the deployer no longer exist.
- [A Deploy Waits for Healthy Pods](0012-zero-downtime-deploys-gate-on-rollout-and-restarts.md): no
  Ansible path remains. The soak Job and `promote.py verify` gate every k8s deploy.
- [daniel-pi0 on Docker](0013-daniel-pi-stays-on-docker.md): nothing reaches the Pi with `-e
  target=daniel-pi`.
- [What the Host Package Builder
  Trusts](0021-the-host-package-builder-trusts-master-plus-green-ci.md): `homelab-checkout-sync` and
  the builder's own package replace the deployer and the builder role it cites.
- [The Cluster Decrypts Its Own
  Secrets](0022-the-cluster-decrypts-its-own-file-with-its-own-key.md):
  `docs/deploy/secret-rotation.md` holds the recipient runbook.

The record on separate locks decided how long `deploy.sh` held the tree lock and which per-service
locks a deploy took. Nothing it decides has a subject. Its tree-lock half stands, through the record
on one lock. No record uses a "Retired" status, so this record supersedes it.

## Governs

The census marker in `hosts/lib/tests/reconcile/test_reconcile_size_census.py` opens "raising CEILING
is an operator ruling" and cites this record. `governs:` names it by that text, so an edit
above it moves nothing.
