---
id: "0011"
title: One Lock for Every Git Tree Write
status: Accepted
date: 2026-08-23
governs: []
---

# One Lock for Every Git Tree Write

## Status

Accepted. The exit-code half was settled on 2026-08-23.

Amended by [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md). The lock still
guards the tree and nothing else; what changed is that `scripts/deploy.sh` holds it only for a
snapshot of `HEAD` and takes per-service locks for the playbook itself. Read the two together:
everything below about what the lock is for, and about contention being a resume point, is
unchanged.

Amended by [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) on
2026-11-12. The decision stands: `scripts/lib/tree_lock.py` still names the tree lock. The
holders that *Context* and *Decision* name, the GitOps timer and `./scripts/deploy.sh`, are
gone: H7.52 retired the timer, and H7.53 deleted `deploy.sh` and the deployer. The holders
are `homelab-checkout-sync` and the eval-run cron. The deploy-ui panel reads the lock and
holds none. Since 2026-11-19 docs-refresh works in its own worktree, writes the primary
checkout not at all, and takes no lock. Since 2026-11-20 eval-run does the same, so
`homelab-checkout-sync` is the only holder.

[Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md) also supersedes [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md), so the [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md) note above is history: nothing holds the
tree lock for a snapshot, and nothing takes a per-service lock. Slices H7.53 to H7.57 make
these statements below history too. They stay as written:

- *Context*, "the GitOps timer on its tick interval"; "the GitOps deployer rewrites the tree
  mid-run"; and "an operator running `./scripts/deploy.sh`": H7.52 retired
  the timer, and H7.53 deleted `deploy.sh` and the deployer's code. `homelab-checkout-sync`
  fast-forwards the primary checkout, and no deploy renders from it.
- *Decision*, the holders `scripts/deploy.sh` and `gitops-deploy.service`, and "a deploy
  targeting the Pi takes it too": H7.53 deleted both holders. H7.55 deleted the playbooks,
  and H7.56 removed ansible-core, so nothing deploys to the Pi from this checkout. The Pi
  installs its own package ([daniel-pi on Docker](0013-daniel-pi-stays-on-docker.md)).
- *Consequences*, "`scripts/deploy.sh` uses the same contract" and "`--check` runs
  unlocked": H7.53 deleted `deploy.sh` and its `--check` and `--dry-run` flags.
- *Consequences*, the deployer timeout test that computed the largest legal `-w`: H7.53
  deleted it with the deployer.
- *Governs*, the `# DECIDED: contention exits 75` marker in `gitops-deploy.service.j2`:
  H7.53 deleted the template and its marker. H7.57 accepted [Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md), which records the
  result.

## Context

Several things deploy from the same checkout: the GitOps timer on its tick interval
(`gitops_deploy_tick_interval` in the role's defaults), an
operator running `./scripts/deploy.sh`, the weekly secret-rotation cron, and the twice-daily
docs refresh. Several Claude sessions can be working the repo at once, each in its own
worktree but all deploying from the one primary checkout.

Every deploy renders its templates from that tree, and the GitOps deployer rewrites the tree
mid-run with a `git pull`. So two overlapping runs are not merely racing for the cluster —
one can be rendering from a tree the other is changing underneath it.

## Decision

A single lock, `/var/lock/server-git-tree.lock`, is taken by every path that reads or writes
the git tree: `scripts/deploy.sh`, `gitops-deploy.service`, the secret-rotate cron and the
docs refresh. It guards the tree, not the cluster, which is why a deploy targeting the Pi
takes it too.

**Contention exits 75 and the systemd unit succeeds.** It is a resume point, not a failure.

## Consequences

**Exit 75 means the lock stayed busy and nothing was deployed.** Callers retry rather than
treat it as an error. `scripts/deploy.sh` uses the same contract.

**Treating contention as failure paged for a week.** Until 2026-08-23 a timeout exited 1, so
every long operator deploy — roughly 20 minutes, holding this same lock — made the timer's
run page through `OnFailure`. Seven such ticks in seven days, each logging nothing at all,
because `flock` died before the deployer started.

**Raising the timeout cannot fix that**, which is why the exit code had to change instead.
The unit's own worst-case lock hold has to fit inside its `TimeoutStartSec` with the wait
added, which leaves the largest legal `-w` at a few hundred seconds — far short of a routine
20-minute deploy.
a deployer timeout test (deleted by H7.53)
computes that bound from the live defaults and goes red if someone tries. (This record
quoted the figures until 2026-09-02, and all three had moved.)

**Contention was not silent starvation.** The `flock` path never writes `last_run`, so
contention outlasting `GITOPS_MAX_AGE_S` paged through the GitOps-Alive monitor. H7.49b removed
that monitor, and nothing pages on a stale `last_run` until H7.52 retires the timer.

**`--check` runs unlocked** because it mutates nothing, and so does `--dry-run`.

## Governs

The `# DECIDED: contention exits 75` marker in
`ansible/roles/setup/gitops_deploy/templates/gitops-deploy.service.j2` — the marker
recording that contention exits 75 and the unit succeeds.
