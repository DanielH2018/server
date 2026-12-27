---
id: "0014"
title: Longhorn Replaces Kopia for Backups
status: Accepted
date: 2026-08-14
governs: []
---

# Longhorn Replaces Kopia for Backups

Kopia is retired, and Longhorn's backup target is the only writer to Backblaze B2. The decision
holds.

## Status

Accepted on 2026-08-14.

## Context

Kopia backed up host paths to B2 for about two years, and its ignore rules recorded what was worth
backing up. Once workload state moved to Longhorn volumes
([Longhorn for Cluster Storage](0006-longhorn-for-cluster-storage.md)), Kopia backed up less and
less while still holding B2 credentials and spending against the same cap.

Two tools writing to one B2 account also made spend impossible to attribute.

## Decision

Kopia is retired. Longhorn's backup target is the only writer to B2, and the B2 credentials in SOPS
are Longhorn's, named `longhorn_b2_*`.

Kopia's ignore rules were translated into Longhorn's terms first
([Daily Backups to R2, Weekly to B2](0007-backup-tiering-r2-daily-b2-weekly.md)).

## Consequences

**The bucket is still called `daniel-server-kopia`.** Never attribute B2 spend to Kopia because of
that name.

**Renaming a secret is not a rotation.** The procedure keeps the registry's date
([renaming a secret](../deploy/secret-rotation.md#renaming-a-secret-not-a-rotation-but-the-audit-cannot-tell)).

**[The Kopia recovery page](../archive/kopia-disaster-recovery.md) describes a retired tool.** It is
kept because the account, the bucket and the recovery vocabulary are still real.

**Retiring Kopia narrowed backups to persistent volumes, on purpose.** Longhorn backs up no host
path that is not on a volume.

## What changed since

- 2026-09-09: the credentials were renamed from `kopia_b2_*`. The first decision had kept the old
  names, to avoid a rename that would read as a rotation.

## Governs

No single line. `governs:` is empty; the decision shows up as the absence of a Kopia role.
