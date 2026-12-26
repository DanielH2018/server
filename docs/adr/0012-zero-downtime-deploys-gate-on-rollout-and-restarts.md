---
id: "0012"
title: A Deploy Waits for Healthy Pods
status: Accepted
date: 2026-08-20
governs:
  - "scripts/renderer/job_files/flux_soak.py#waits only while a gated alert is pending"
  - "scripts/renderer/job_files/flux_soak.py#W is this alone, by the operator"
---

# A Deploy Waits for Healthy Pods

A deploy is not done when the objects apply. It is done when the new pods are healthy and stay that
way. The decision holds, and a soak Job checks it after each promotion.

## Status

Accepted on 2026-08-20.
[Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) moved the
gate into the soak Job, and the operator shortened its wait on 2026-12-24 and 2026-12-25.

## Context

Applying is not shipping: an apply succeeds when the API server accepts the object, long before a
pod runs. Two things made a simple check worthless.

`kubectl wait --for=condition=Available` returns at once, because the previous ReplicaSet already
satisfies it. It reports on the old pods.

Readiness also turns a Deployment Available before a bad liveness probe starts killing it, so a
rollout check alone reports green on a workload that is about to crashloop.

## Decision

A deploy gates on two things, and both must hold:

1. The **new** ReplicaSet is rolled out: observed generation caught up, and every replica updated,
   ready and available. This is `rollout status`, not `wait --for=condition=Available`.
1. A stability soak: no container restarts.

An unreadable signal counts against the deploy, so the gate fails closed.

The [soak Job](../deploy/flux-deploy-plane.md#the-soak-job) applies this to each promoted revision R
and judges the services R changed:

- It waits W past the last pod to become Ready after R reached the cluster. W is 90 seconds, the
  scrape and evaluation allowance: long enough for a fault present at that moment to be a pending
  alert.
- At the end of W it passes, unless a critical or `verify="true"` alert that activated after R is
  pending. Then it waits until one fires or none is pending. The wait ends at the longest `for:`
  among those services' alert rules plus the allowance, or later when a pending alert needs longer
  to finish its own hold.
- It fails on a restart after first Ready, and on such an alert that activated after R.
- It reports, and does not fail on, a fault that predates R, such as a container that was already
  crash-looping and that R left as it was. When it cannot show that, it fails and says so.
- It fails closed on a missing Ready sample, a restart inside a scrape gap, or a pod it cannot map to
  a service.

Its verdict is the `flux/soak` commit status, which `promote.py verify` waits on. A `failure` holds
promotion. For a revision that changes no snapshot role, it also resets `prod` to `last-good`.
`land.sh` then runs `probe.py health`, which applies the two gates with a 180-second restart window.

## Consequences

**A workload with no readiness probe cannot be fully gated.** Its role sets `k8s_autodeploy: false`,
which stops Renovate from merging an image bump unattended. Some workloads cannot have a probe: a
scratch image running an outbound loop has no listener and no shell.

**A role's deploy can restart several workloads.** The renderer restarts each workload that reads a
ConfigMap or Secret of its role's render, stateful ones included
(`scripts/renderer/renderer_lib/restart.py`).

**A pod gate cannot see application-level breakage.** Nineteen dead Grafana panels rendered nothing
for 55 minutes behind a healthy pod. Verify a deploy by exercising what changed.

**A rollout restart by the read-only ServiceAccount still prints success.** Read live state.

**A deploy that stops half way can be worse than none** where order matters. A policies-first deploy
that aborted left four routes returning 5xx for 17 minutes.

## What changed since

- 2026-12-24: the soak waits past W only while an alert that can fail it is pending. W had been up
  to 990 seconds. The accepted cost: a crash or a fast alert that starts after W pages but does not
  stop the deploy.
- 2026-12-25: W dropped to 90 seconds from at least 210. In 29 days about 613 soaks passed and one
  failed, on a crash older than the deploy. The soak also stopped failing a revision for a fault that
  predates it.
- The Ansible deploy path is gone. The soak Job's script is
  `scripts/renderer/job_files/flux_soak.py`, not the `k8s/roles/manifests/` path that *Governs*
  names.

## Governs

`governs:` names two markers, the one on W's length and the one on the soak's wait past W. The gates themselves have no
single line. The Ansible gate lives in `scripts/diagnostics/probe.py health`
and in the shared rollout tasks. The Flux gate lives in
`k8s/roles/manifests/files/flux_soak.py` and in `promote.py verify`.
