---
id: "0011"
title: One Lock for Every Git Tree Write
status: Accepted
date: 2026-08-23
governs: []
---

# One Lock for Every Git Tree Write

One lock guards every job that writes the git tree, and a job that finds it busy skips its run
without failing. The decision holds. One job takes the lock: `homelab-checkout-sync`.

## Status

Accepted on 2026-08-23.
[Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md)
removed the other jobs that took the lock.

## Context

Several things deployed from the same checkout: a deploy timer, an operator, the secret-rotation
cron and the docs refresh. Each deploy rendered its templates from that tree, and the timer rewrote
the tree mid-run with a `git pull`. One run could render from a tree another was changing.

## Decision

A single lock, `/var/lock/server-git-tree.lock`, is taken by every path that reads or writes the git
tree. It guards the tree, not the cluster.

**Contention exits 75 and the systemd unit succeeds.** It is a resume point, not a failure.

## Consequences

**Exit 75 means the lock stayed busy and nothing happened.** The job runs again later.
`homelab-checkout-sync.service` runs under `flock -n -E 75` and counts 75 as success.

**Treating contention as failure paged for a week.** A timeout exited 1, so every long operator
deploy made the timer's run page, seven times in seven days, with nothing in the log. A longer lock
wait could not fix it: the unit's own timeout left no room to wait out a 20-minute deploy. The exit
code had to change.

## What changed since

- No deploy renders from the checkout: CI renders, and Flux applies.
- The docs refresh and the eval run work in their own worktrees and take no lock. The deploy-ui
  panel reads the lock and holds none.
- The `# DECIDED:` marker that *Governs* names was deleted with the deploy timer.
- [Separate Locks for the Tree and Each Service](0017-the-tree-lock-guards-the-tree-not-the-cluster.md)
  shortened how long the lock was held. That later record is superseded.

## Governs

The `# DECIDED: contention exits 75` marker in
`ansible/roles/setup/gitops_deploy/templates/gitops-deploy.service.j2` — the marker
recording that contention exits 75 and the unit succeeds.
