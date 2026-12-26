---
id: "0006"
title: Longhorn for Cluster Storage
status: Accepted
date: 2026-08-01
governs: []
---

# Longhorn for Cluster Storage

Longhorn provides the cluster's storage and ships its volumes off site. The decision holds.

## Status

Accepted on 2026-08-01, as part of
[k3s Runs the Cluster](0002-k3s-over-docker-compose-for-the-cluster-nodes.md).

## Context

Every service bind-mounted local state under Docker, which is what made Docker Swarm useless here.
Choosing k3s only pays off if a pod can be rescheduled and still find its volume, which needs
replicated storage that the cluster manages.

Longhorn also backs up whole block volumes to an S3-compatible target. That offered a way off the
host-level backup tool for anything on a persistent volume.

## Decision

Longhorn provides the cluster's storage. Workload state lives on Longhorn PersistentVolumes rather
than host paths, and Longhorn's own backup target ships those volumes off site.

## Consequences

**A volume's size must be a multiple of its block size.** Longhorn refuses anything else at deploy
time. `tests/longhorn/test_pvc_sizes_match_block_size.py` catches it first.

**`actualSize` is not filesystem usage.** A successful cleanup inside a volume can leave
`actualSize` unchanged. Count what the tool deleted instead.

**The Longhorn API only answers from the node-local manager.** Dialing the ClusterIP is a coin flip,
so resolve the local manager pod first.

**Its state metrics are one-hot over a label.** Counting series returns the total volume count for
every state.

**A revert needs maintenance mode**: the volume attached with `disableFrontend`, not detached.
Snapshot deletion is an asynchronous purge.

**The engine's HTTP delete bypasses admission**, where `kubectl delete` does not. `error=lost` is
that path's success state.

**A Job that touches storage has a bimodal cost without a node pin**: 3.02 seconds against 37.57
seconds for the same Job, almost all of it image pull on the cold node.

## Governs

No single line. The decision is expressed by the Longhorn StorageClass and by every role's
PVC, so `governs:` is empty.
