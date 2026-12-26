---
id: "0017"
title: Separate Locks for the Tree and Each Service
status: Superseded by ADR-0029
date: 2026-09-11
governs: []
---

# Separate Locks for the Tree and Each Service

This record is superseded by
[Each Host Has Its Own Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md).
Nothing it decided exists: no deploy runs from the checkout, and no service has a deploy lock.
[One Lock for Every Git Tree Write](0011-one-lock-serialises-every-deploy-path.md) still guards the
tree.

## Status

Superseded by that record on 2026-11-12. Accepted on 2026-09-11.

## Context

The deploy script held the git tree lock for the whole playbook. A routine deploy held it for a
median 102 seconds, mostly waiting on rollouts that read no file from the tree. Two landings on
unrelated services queued behind each other for work that could not have conflicted.

Two options were rejected. Releasing the lock early without a snapshot would let the playbook render
from a tree that a `git pull` was changing. A full clone per deploy would cost a clone each time and
a second object store.

## Decision

`scripts/deploy.sh` holds the tree lock only to copy `HEAD` into a detached worktree, then runs the
playbook against that snapshot. The cluster is locked by one lock per service instead, with an
exclusive lock over all of them for a full run.

## Consequences

**Deploys of different services could run together**, and two deploys of the same service still
queued.

**An uncommitted edit was no longer deployed**, because the snapshot held only the commit.

**The lock order was fixed** (all services first, then each in sorted order), so the two holders
could not deadlock.

## Governs

The `# DECIDED:` marker recording the lock order in
`ansible/roles/setup/gitops_deploy/files/deployer_lib/deploy_locks.py`, the one in
`scripts/deploy_tools/deploy_lib/under_locks.py` recording that the wrapper takes that order off
`deploy_locks.plan` rather than carry a copy of it (issue #2054 — the shell's own copy agreed
with the deployer's only through a test, and a disagreement is a deadlock), and the one in
`deploy_lib/under_locks.py` recording that a
snapshot's owner is an advisory lock rather than the pid in its name. The anchors are the
markers' own text: a line number is wrong the moment anything above it moves, and these three
moved twice while this record was being written.
