---
id: "0018"
title: "CI Only on GitHub's Runners"
status: Superseded by ADR-0032
date: 2026-09-28
governs: []
---

# CI Only on GitHub's Runners

This record is superseded by
[Heavy CI Jobs May Run in the Cluster](0032-cis-heavy-jobs-may-run-on-runner-pods.md). The
repository stays public and every job runs on GitHub's runners, as decided here. The newer record
allowed runner pods in the cluster, and
[No Self-Hosted CI Runner](0054-ci-gets-no-self-hosted-runner.md) has since ruled them out.

## Status

Superseded by that record. Accepted on 2026-09-28.

## Context

The private-repository Actions allowance ran out in one day on 2026-09-21, and
[a spike](../archive/self-hosted-runner-spike.md) measured a runner on `daniel-server` instead.

**GitHub bills Actions minutes on private repositories only.** The repository is public, so a
self-hosted runner saves no money.

**A self-hosted runner on a public repository runs fork pull requests on the runner's host.**
`daniel-server` holds the age key, a `gh` token with `repo` and `workflow` scopes, and a node of the
cluster. Arbitrary code there is a total compromise of the homelab. The only workable runner setup
was therefore a private repository with every job self-hosted.

That setup was priced on `daniel-server`: CI takes 1.4 times as long when idle and 2.8 times as long
beside two agents, the four `pytest` shards collapse to one job, and agents lose most of their spare
memory. A private repository also loses free code scanning.

## Decision

The repository stays public, and every CI job stays on GitHub-hosted runners. No runner role is
built. Secrets stay in the tree in the form
[Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md) records, which is what makes a
public tree safe.

## Consequences

**The Actions bill is zero**, and the allowance cannot run out again.

**Every commit, workflow log and issue body is public, immediately and permanently.** A committed
plaintext secret is published. gitleaks and SOPS exist to prevent that.

**A fork pull request runs on GitHub's machines with a read-only token.** Nothing a contributor
writes runs on homelab hardware.

**A runner as a host process on a public repository is the one unsafe combination.**

## Governs

No line in the tree enforces this. A repository's visibility is a GitHub setting, in the same
way the [Code Scanning on Default Setup](0016-code-scanning-stays-on-default-setup.md) record's code-scanning choice is, so `governs:` is empty. The nearest thing to
enforcement is the `workflow-runners-are-pinned` row of
`tests/repo/census_rows/test_census_rows_workflows.py`, which rejects the
`self-hosted` label — it fails by accident of its regexes rather than by referencing this
decision, so it carries no marker.
