---
id: "0054"
title: No Self-Hosted CI Runner
status: Accepted
date: 2026-11-20
governs:
  - "hosts/components/github-checks/templates/github-ruleset-drift.sh.j2#a fork's pull request waits for approval"
---

# No Self-Hosted CI Runner

Every CI job runs on GitHub's own runners. The homelab runs no CI runner, on a host or in the
cluster, and pays for no GitHub plan. The repository is public, so GitHub charges nothing for the
jobs and runs at most 20 at once. CI gets faster by starting fewer jobs.
[CI Speed and Limits](../deploy/ci/ci-throughput.md) says how it does that.

## Status

Accepted. The operator ruled this on 2026-11-20, and the ruling was moved into this record on
2026-12-26. It supersedes
[Heavy CI Jobs May Run in the Cluster](0032-cis-heavy-jobs-may-run-on-runner-pods.md).

## Context

The record this one supersedes allowed the two heavy CI jobs to run in pods in the cluster, to
relieve GitHub's limit on jobs at once. No runner was ever put in service. Measurements on
2026-11-20 gave three facts against one:

- **Pods reach little of what fills the limit.** A pod could serve only a run that a launcher on
  daniel-box started, which left out pull-request runs.
- **A pod is slower than a hosted job.** It wins only when a hosted job waits more than about 100 s
  for a runner.
- **The hosts are busy at the same times CI is**, and short of memory. One run's heavy jobs need
  about 5 GiB.

GitHub's Pro plan raises the limit to 40 jobs. The operator declined to pay for it.

## Decision

CI gets no self-hosted runner and no paid GitHub plan. The repository stays public.

## Consequences

**A busy hour can still fill the 20 jobs**, and later runs wait. The answers are to batch pull
requests, to run fewer tests for each one, and to split the slowest job.

**No code from a pull request runs on homelab hardware through CI.** Agent sessions run the same
tests on daniel-box and daniel-server themselves.

**A fork's pull request waits for approval before any workflow runs.** The earlier record required
that setting for its pods. The setting stays, and the daily check on it stays.

**The question reopens on one of three changes:** the heavy jobs a launcher could start come to hold
more than about a third of the limit, the operator reopens paid capacity, or the repository goes
private. A new runner would have to meet the conditions the superseded record lists.

## Governs

The check that reads the fork approval policy is in
`hosts/components/github-checks/templates/github-ruleset-drift.sh.j2`. The `# DECIDED:` marker
there opens "a fork's pull request waits for approval" and cites this record.
`hosts/tests/repo_crons/test_github_ruleset_drift.py` holds its accepting and rejecting cases.
