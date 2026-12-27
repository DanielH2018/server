---
id: "0010"
title: A Homemade Deployer over Argo CD and Flux
status: Superseded by ADR-0020
date: 2026-08-21
governs: []
---

# A Homemade Deployer over Argo CD and Flux

This record is superseded by
[Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md). It kept a
homemade pull-based deployer. That deployer is gone, and Flux applies the cluster.

## Status

Superseded by that record. Accepted on 2026-08-21.

## Context

A timer on `daniel-box` fetched the repo, gated on CI, deployed what was eligible, health-gated the
result and rolled back on failure. Ansible rendered the templates and applied them. The question was
whether a GitOps controller should replace that. A controller only helps if applying moves into the
cluster.

Argo CD was rejected on two grounds. It has no native SOPS support, and the homelab's secrets are
SOPS with age. Its default footprint was about 1.25 GiB of memory requests before Redis, on a
`daniel-box` already at 65% memory.

Flux fit better: its controllers run at about 30 MiB each and it decrypts SOPS natively. What
stopped a full replacement was the deployer's decision logic, which encoded about ten recorded
incidents, most with no equivalent in a controller.

## Decision

Keep the Ansible-rendered, pull-based deployer. Reject Argo CD. Evaluate Flux and defer it.

The one capability a Kustomize port would have added, schema checks on the rendered manifests, was
obtained without it.

## Consequences

**A merge was not a deploy.** The deployer applied only image-pin bumps to services that allowed it,
and a broad change could stop it from even moving the checkout forward.

**The decision logic was ours to maintain.** That was the accepted cost of not adopting a
controller.

[The evaluation](../archive/gitops-argo-flux-evaluation.md) recommended adding Flux in narrow
slices. This record deferred that, and
[Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md) took it up.

## Governs

No single line. `governs:` is empty; the decision is expressed by the existence of
`ansible/roles/setup/gitops_deploy/` and the absence of any controller.
