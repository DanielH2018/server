---
id: "0002"
title: k3s Runs the Cluster
status: Accepted
date: 2026-08-01
governs: []
---

# k3s Runs the Cluster

The cluster runs k3s, with one control plane on `daniel-box`. The decision holds. Flux applies the
cluster, and a third node, `daniel-pi5`, has joined as an agent.

## Status

Accepted on 2026-08-01, and carried out by 2026-08-14.
[Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) changed how a
change reaches the cluster.

## Context

About 50 services ran as Docker Compose stacks split across `daniel-box` and `daniel-server`. Three
goals drove a change: headroom, a use for `daniel-server` once `daniel-box` proved the stronger
machine, and resilience against one host's failure.

Docker Swarm was the cheaper option. It was rejected because Swarm reschedules containers but not
their data. Every service bind-mounted local state, so a rescheduled container would have pointed at
a directory that did not exist on its new host.

Two nodes cannot form a quorum, and a highly available control plane needs three. The choice was
therefore between a single-control-plane orchestrator and staying on Compose.

## Decision

k3s, with a single control plane on `daniel-box` and `daniel-server` as an agent. Longhorn provides
replicated storage, so a rescheduled pod finds its data, which Swarm could not offer. The server
runs with `--cluster-init` to keep a highly available control plane possible later.

The migration ran service by service with the Docker stack live throughout. Every step had a
per-service rollback, and there was no big-bang cutover.

## Consequences

**`daniel-box` is a single point of failure for the control plane.** Accepted knowingly: two nodes
cannot form a quorum, so the alternative was no cluster.

**Docker is gone from both cluster nodes.** Anything that shells out to `docker` on them fails.

**`promote` and Flux are the write path to the cluster's workloads.** Plain `kubectl` authenticates
as a read-only ServiceAccount and `sudo` is denied. Every fix is therefore a deploy. Flux removes an
object it owns once the repo stops rendering it.

## What changed since

- `daniel-pi5` is a k3s agent node, with a taint that keeps most pods off it. `daniel-box` is still
  the only control plane.
- **On 2027-01-01 the operator kept `daniel-box` as the only control plane, although a third node
  exists.** Three leaders keep the cluster up only while two of them run. In four of the five long
  outages since 2026-12-05, both servers were off together. The third leader would be `daniel-pi5`,
  whose SD card takes 14 ms to confirm a write against under 2 ms on the servers, and every k3s
  upgrade would wait for it. When `daniel-box` is gone for good,
  [daniel-server takes over](../recovery/running-without-daniel-box.md) by hand.
- As decided, Ansible applied the cluster.
  [Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) replaced it.

## Governs

No single line. The decision is expressed by the existence of `k8s/roles/` and the
absence of Docker on both nodes, so `governs:` is empty.
