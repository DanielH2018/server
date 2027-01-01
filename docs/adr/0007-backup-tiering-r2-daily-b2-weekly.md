---
id: "0007"
title: Daily Backups to R2, Weekly to B2
status: Accepted
date: 2026-08-16
governs: []
---

# Daily Backups to R2, Weekly to B2

A small set of volumes goes to Cloudflare R2 every day, and every other backed-up volume goes to
Backblaze B2 once a week. The decision holds, and more volumes have joined the daily tier.

## Status

Accepted on 2026-08-16, after five Backblaze B2 transaction-cap events. It has applied since
2026-08-17.

## Context

Backblaze B2 charges per API transaction, and the account has caps. The homelab hit them five times.
The operator declined to raise them, so usage had to fit the budget.

Longhorn backs up whole block volumes and cannot exclude a path, as Kopia's ignore rules could. Each
Kopia rule was translated in one of three ways: a whole-tree exclusion became a whole-volume
`no-backup`, a high-churn path moved to an emptyDir, and everything else became a matter of cadence.

Block-level incrementals make static data nearly free after the first full backup, because unchanged
blocks are never uploaded again. Churn spends transactions, not size.

A second risk was concentration. One cap day carrying a batch of volumes breaks a budget that is
adequate on average.

## Decision

Two backup targets, split by what the data is worth and what it costs.

**Daily, to R2.** R2 exists so that these survive a B2 account failure: a cap, a billing problem or
a lockout. The tier holds:

- the TLS material, the SSO store and the two home-automation stores;
- the Airflow warehouse, because a week-old restore loses history its sources no longer hold;
- n8n's workflow export, `n8n-export`.

**Weekly, to B2.** Every other backed-up volume has a shard, a weekday from 0 (Sunday) to 6, so no
single cap day carries a batch. A week-old worst-case restore for this set is an accepted trade.

`k8s/services.yml` declares the tiers. The daily tier is the `backup_claims` of each home-critical
service, plus every `r2_backup_claims`. The weekly tier is every `weekly_backup_claims`.

## Consequences

**The tier is a property of the volume, not of the group.** Read `spec.backupTargetName`. Inferring
the target from a volume's group gets it wrong.

**Longhorn's retention is per job, not per volume.** Moving a volume between tiers strands the rest
of its old job's set under no retention at all.

**Pruning costs transactions per deleted backup**, at about 1.28 list operations per stored block.
Drain a target before you arm it, not after. The orphan reaper is worse: it pays a full prune per
stray backup, and seven strays measured about 3,640 class-C transactions, 1.5 times the daily cap.

**A failing target retries at 200 to 260 requests a minute**, whatever the poll interval says.
Blanking the target stops it. Waiting does not.

**A blank target URL reads as disarmed.** Backup health lists both BackupTargets and reads a blank
`spec.backupTargetURL` as a disarm. It checks no volume on that target, and names the target and the
count of unchecked volumes in the verdict's `DISARMED` note. A failed list call, or a list that
lacks the `default` or the `r2` target, is a problem and never a disarm. Otherwise an unreadable
cluster would suppress the whole backup monitor behind a green light.

**A target held by the break-glass annotation reads red until the break-glass ends.** When a disarm
PR cannot reach the cluster, the operator annotates both BackupTargets with
`kustomize.toolkit.fluxcd.io/reconcile=disabled` and blanks their URLs by hand
([break-glass](../recovery/break-glass.md)). Flux skips an annotated target, so its URL no longer
reflects git. Backup health reports it as a problem, never as a disarm. The operator removes the
annotation at step 4 of the break-glass, only once `longhorn-backup`'s
`status.lastAppliedOriginRevision` names the disarm commit or a descendant.

**A volume that moves tiers waits a shard week for coverage.** The rotation check matches the tier's
RecurringJob label. `longhorn-reconcile` stamps `homelab/tier-since` on a moved volume, and backup
health allows the wait for the tier's own age limit counted from that stamp
(`scripts/lib/longhorn_lib/longhorn_backup_health_logic.py:check_tier`). A volume moved from the
daily tier keeps its daily backups as its off-site copy meanwhile.

**A new or overdue weekly volume is seeded.** The `longhorn-seed` CronJob backs up each weekly
volume that has no usable backup, or whose newest one is older than 174 h. A failed or skipped
weekly run therefore repeats by itself. A seed carries the tier's label, so it counts
(`k8s/roles/longhorn-seed/files/longhorn_seed.py:backup_manifest`). A volume with no completed
backup pages once `NO_COPY_GRACE_S` passes.

**A cap denial reads as data loss.** A class-B 403 surfaces as a `cannot find … in backupstore` error. Check
the caps before you treat a backup as missing.

## What changed since

Each change to the daily tier, and one return to the weekly tier:

- 2026-11-20: the Airflow warehouse volume joined R2. Scrutiny keeps daily SMART readings for about six
  days and Home Assistant's recorder keeps seven, so no backfill can re-derive a lost week.
- 2026-11-26: the operator moved `vaultwarden-data` to R2. The R2 tier carries no object lock
  ([Locked Backup Buckets](0041-b2-weekly-and-r2-etcd-snapshots-are-locked.md)),
  so the operator also keeps
  [the offline vault export](../recovery/break-glass.md#the-offline-vault-export), which survives a
  deletion of the bucket.
- 2026-12-09: the operator put `n8n-export` on R2. A nightly CronJob writes one JSON file per
  workflow, without credentials, so a workflow restores without the `n8n-data` volume. The export
  goes to no git repository, because the repo is public and an export carries webhook paths that
  bypass Authelia.
- 2026-12-24: the operator put `jellyfin-config` back on a weekly B2 shard, Monday, after it had been
  off backup to save B2 storage. B2 held 4.80 GB of its 10 GB. A library rescan rebuilds the library
  but not the users, watch history or plugin settings. The media library has no backup.
- 2026-12-28: Vaultwarden was removed. Its volume, `vaultwarden-data`, keeps its place on R2 until the
  operator rules on the stored data.
- 2027-01-01: the operator ruled that the volume `vaultwarden-data` and its backups are to be deleted.
  The role that declared its claim was removed.

## Governs

No single line. The tier lists, `k3s_longhorn_r2_volumes`, `k3s_longhorn_weekly_volumes` and
`k3s_longhorn_nobackup_volumes`, live in the defaults of the `longhorn-reconcile` role
(`k8s/roles/longhorn-reconcile/defaults/main.yml`). That role's CronJob applies them to
the cluster, so `governs:` is empty. The arm flags `k3s_longhorn_backup_armed` and
`k3s_longhorn_r2_armed`, the RecurringJob schedules and the retain counts live in the defaults of
the `longhorn-backup` role (`k8s/roles/longhorn-backup/defaults/main.yml`), which Flux
applies.
