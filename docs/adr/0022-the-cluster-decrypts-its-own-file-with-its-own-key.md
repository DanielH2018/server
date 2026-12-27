---
id: "0022"
title: The Cluster Decrypts Its Own Secrets
status: Accepted
date: 2026-10-15
governs: []
---

# The Cluster Decrypts Its Own Secrets

The cluster and each host decrypt secrets with a key of their own. That holds. The separate copy
files this record created are gone: each secret has one file.

## Status

Accepted on 2026-10-15 for the cluster and on 2026-10-23 for the hosts.
[Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) superseded
the storage half on 2026-12-24.

## Context

Under [Secrets Encrypted in Git](0003-sops-with-age-for-secrets-at-rest.md), the machine running a
deploy decrypted, and the cluster received plaintext Secrets. Once Flux applies the cluster
([Flux Deploys the Cluster](0020-flux-applies-the-cluster-from-a-promoted-artifact.md)), the cluster
must decrypt something itself.

SOPS multi-recipient is OR: a key that decrypts a file decrypts every value in it. One file,
`secrets/secrets.yml`, held every value. Three options existed:

- **Give the cluster a host key.** It would decrypt everything, including host credentials and
  off-box recovery material, with a key that anything able to read Secrets in `flux-system` can read.
- **Add a cluster key to the source file.** This has the same exposure.
- **Give the cluster a dedicated key and its own files**, holding only the values its render
  references.

## Decision

The cluster has its own age key. Its private half lives in the Secret `flux-system/sops-age` and in
the operator's password manager, and nowhere else. The cluster decrypts only what it reads.

## Consequences

**The cluster key is one more key to keep.** The rotation registry does not track it. Rotating it is
operator-only
([rotating the cluster key](../deploy/secret-rotation.md#rotating-the-cluster-key)). Losing it means
generating a new one and re-encrypting the files the cluster reads, from a host. That needs
nothing from the cluster.

## Amendment: each host decrypts its own file, with its own key

A host's package carries its secrets, and `homelab-secrets.service` decrypts them at boot, so the
host needs a key. The options rejected were:

- **A recipient key for the source file**, which would have given a Raspberry Pi on an SD card the
  whole store.
- **A copy of the source file in each package**, which would have published every package on every
  secret change.

Instead, a host that runs from a package has its own age key, `/etc/homelab/age.key`, and decrypts
only the values its own files name. A host's key is a recipient of nothing else.

Every file is also encrypted to daniel-box's operator key and the off-site recovery key, so either
of those two opens everything.

**Losing a host's key exposes only what that host reads.** The secrets to rotate are those whose
files list its public key, and [break-glass](../recovery/break-glass.md) has the procedure.

## What changed since

- As decided, the cluster and each host had a separate file of values copied from
  `secrets/secrets.yml`, written by operator tools and checked in CI, with a creation rule each in
  `secrets/.sops.yaml`. None of that exists.
  [Each Secret Has Its Own File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) encrypts
  each secret's single file to the machines that read it.

## Governs

No single line. `governs:` is empty; the decision is expressed by the creation rules in
`secrets/.sops.yaml` and by `scripts/secrets_mgmt/host_secrets.py`.
