---
id: "0009"
title: Pods Refuse Traffic by Default
status: Accepted
date: 2026-08-16
governs: []
---

# Pods Refuse Traffic by Default

Every pod in the `homelab` and `observability` namespaces refuses incoming connections that no
policy allows. The decision holds. It covers ingress only.

## Status

Accepted on 2026-08-16, and enforced since 2026-08-20.

## Context

Kubernetes admits every pod-to-pod connection by default, and a NetworkPolicy only constrains the
pods it selects. No policy covered a whole namespace, so about 50 workloads accepted connections
from anything in the cluster. Traefik, Authelia and CrowdSec cover traffic from outside and do
nothing about traffic already inside.

The threat is one compromised or misbehaving workload reaching every other one, including those that
hold credentials.

## Decision

Default-deny ingress at namespace scope. Every pod in `homelab` and `observability` is fenced unless
it carries the `netpol-baseline-exempt` label. One place declares the exempt set, with a reason per
entry. A check in the cluster fails the deploy if the live set differs from the declared one.

The rollout ran in five steps, because a default-deny that breaks callers looks like an outage.

## Consequences

**Egress is enforced, except in the first seconds of a pod's life.** A test on 2026-11-25, on k3s
v1.37.2+k3s1, ran a pod under deny-all egress and an unfenced control on each node. Both dialed a
LAN node, a pod, the API Service and the internet for 90 seconds. The control connected every time.
The fenced pods connected on their first dial, at 0 s, on seven of eight rows, and never again. The
next dial came about 3 s later, so the gap is shorter than that. An egress policy therefore does not
stop a pod that dials as it starts. Test an egress rule with an unfenced control beside it, and do
not trust that the object exists.

**Narrowing an allowlist needs a caller census first.** Two of three narrowings broke callers inside
the range that was being treated as the attacker. Authelia's `remote_ip` log is the census tool.

**A census that excludes a workload's own role still misses callers**: its siblings' init containers
are not visible that way.

**Ports are pod ports, not Service ports.** Traefik's 80 and 443 are really 8000 and 8443.

**A sidecar arrives as its host pod.** The CrowdSec agent inside Authelia is `app=authelia` to any
policy.

**kube-router's source-pod lookup lags pod creation**, so a Job that dials as it starts can fail.
Rules with no `from:` clause are not affected.

**This record keeps no counts of exempt workloads**, because a count goes stale within a day. Query
the cluster.

## Governs

No single line. `governs:` is empty; the exempt set and its reasons live in
`k8s/roles/netpol-baseline/defaults/main.yml`.
