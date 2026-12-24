---
id: "0007"
title: Backups are tiered — R2 daily, B2 weekly and sharded across the week
status: Accepted
date: 2026-08-16
governs: []
---

# ADR-0007: Backups are tiered — R2 daily, B2 weekly and sharded across the week

## Status

Accepted. Reached over five Backblaze B2 transaction-cap events between 2026-08-12 and
2026-08-16, and current behaviour since both targets were re-armed on 2026-08-17.

Amended on 2026-10-22 (H1.7a). The tier lists moved to the `longhorn-reconcile`
role's defaults, and backup health takes each target's arm state from its live URL. The
decision is unchanged. *Consequences* gains the monitor's new behaviour, and *Governs* names
the new home of the lists.

Amended again on 2026-10-22 (H1.7b). The `longhorn-backup` tag owns the backup
targets, so the arm flags, the schedules and the retain counts moved to that role's defaults.
*Consequences* gains the break-glass case: a target held by the reconcile-disabled annotation
reads red until the break-glass ends. The decision is unchanged.

Amended on 2026-11-20. The Airflow warehouse volume, `airflow-postgres-data`, joins the
daily R2 tier as the one volume outside the home-critical set. Its daily rollups outlive
their sources: Scrutiny keeps daily SMART readings for about six days, and Home Assistant's
recorder keeps seven. A week-old restore would therefore lose days that no backfill can
re-derive, which is the trade *Decision* accepts for the B2 set. A `containers_list` entry
declares such a volume in `r2_backup_claims`, and *Decision* names it.

Amended on 2026-11-26. The operator moved the password vault, `vaultwarden-data`, from a
weekly B2 shard to the daily R2 tier. A week of edits to stored credentials is too much to
lose. The R2 tier carries no object lock (ADR 0041), so the operator keeps an offline encrypted
export of the vault as the copy that survives a deletion of the bucket. *The offline vault
export* in [the break-glass doc](../recovery/break-glass.md#the-offline-vault-export) has the
steps.

Amended on 2026-12-09. The operator ruled that n8n's workflow export goes to a new claim,
`n8n-export`, on the daily R2 tier
([#11563](https://github.com/DanielH2018/server/issues/11563)). The `n8n-export` CronJob
writes one JSON file per workflow there each night, credentials excluded, so a workflow
restores without the `n8n-data` claim. The repo is public and an export carries webhook paths
that bypass Authelia, so the export goes to no git repository.

Amended on 2026-12-24. The operator put `jellyfin-config` back on a weekly B2 shard,
Monday, and so reversed the 2026-12-05 ruling that took it off backup. That ruling's reason was
B2's storage cap filling, and B2 held 4.80 GB of its 10 GB on 2026-12-24. A library rescan
rebuilds the library, and not the users, watch history or plugin settings. The media library
stays without a backup.

## Context

Backblaze B2 charges per API transaction, and the account has caps. The homelab hit them
five times. The operator declined to raise the caps, which fixed the shape of the problem:
usage had to fit the budget rather than the budget growing to fit usage.

Kopia's path-level ignore rules encoded two years of judgement about what was worth backing
up. Longhorn cannot express a path exclude — it backs up whole block volumes — so every rule
had to be translated rather than carried over. Each translated one of three ways: a
whole-tree exclusion became a whole-volume `no-backup`; a high-churn path became an emptyDir
diversion in the pod spec; everything else became cadence.

The key economic fact is that block-level incrementals make *static* weight nearly free
after the first full backup, because unchanged blocks are never re-uploaded. Churn is what
spends transactions, not size.

A second failure mode was concentration: a single cap-day carrying a batch of volumes is how
a budget that is adequate on average still breaks.

## Decision

Two backup targets, split by what the data is worth and what it costs.

Four volumes go to Cloudflare R2 daily: the TLS material, the SSO store and the two
home-automation stores. R2 exists so that these survive a B2 account-level failure — a cap,
a billing problem or a lockout. Since 2026-11-20 the Airflow warehouse joins them, because a
week-old restore of it loses history its sources no longer hold. Since 2026-11-26 the
password vault joins them, because nothing re-derives a credential edited that week. Since
2026-12-09 n8n's workflow export joins them. The `longhorn-reconcile` role's
`k3s_longhorn_r2_volumes` list is the whole daily tier.

Every other backed-up volume goes to B2 weekly, sharded across the seven weekdays by list
index modulo the day of week, roughly three volumes a day, so no single cap-day carries a
batch.

A week-old worst-case restore for the B2 set is an accepted trade.

## Consequences

**The tier is a property of the volume, not of the group.** Read `spec.backupTargetName`;
inferring the target from which group a volume is in gets it wrong.

**Longhorn's retention is per job, not per volume.** Moving a volume between tiers strands
the rest of its old job's set permanently under no retention at all.

**Pruning costs transactions per deleted backup**, at roughly 1.28 list operations per stored
block — so a target must be drained before it is armed, not after. The orphan reaper is worse:
it pays a full prune per stray backup, and seven strays measured about 3,640 class-C
transactions, one and a half times the daily cap.

**A failing target retries at 200 to 260 requests a minute**, ignoring the poll interval.
Blanking the target is what stops it, not waiting.

**Disarming a target makes its monitor permanently red**, so the monitor has to be gated too
— and what was suppressed has to be named, or a real failure hides behind a deliberate one.
The next consequence records how the gate works since 2026-10-22.

**Backup health takes each target's arm state from its live URL, so a disarm no longer turns
the monitor red.** The reader lists both BackupTargets and reads a blank
`spec.backupTargetURL` as a disarmed target. It checks no volume on that target and names the
target in the verdict's `DISARMED` note, with the count of volumes it did not check. The
reader reports what the cluster holds, whichever tool wrote it: the `setup/k3s` tasks until
H1.7b moved the targets, Flux through the `longhorn-backup` tag after. No baked copy of an arm
flag can disagree with the cluster. A failed list call, or a list that lacks the `default` or
the `r2` target, is a problem the reader reports. It is never read as a disarm, because a
monitor that took an unreadable cluster for a disarm would suppress the whole backup plane
behind a green light.

**A target held by the break-glass annotation reads red until the break-glass ends.** When a
disarm PR cannot reach the cluster, the operator annotates both BackupTargets with
`kustomize.toolkit.fluxcd.io/reconcile=disabled` and blanks their URLs by hand
(`docs/recovery/break-glass.md`). Flux skips an annotated target, so its blank URL no longer reflects
git. The reader reports an annotated target as a problem even when its URL is blank, and never
as a disarm. The monitor stays red until step 4 of the break-glass removes the annotation, which
the operator does only once `longhorn-backup`'s `status.lastAppliedOriginRevision` names the
disarm commit or a descendant. A forgotten break-glass therefore cannot leave a target
suppressed behind a green monitor.

**A volume that moves tiers waits a shard week for coverage.** The rotation check matches the
tier's RecurringJob label, and a seed counts because it carries that label
(`k8s/roles/longhorn-seed/files/seed_backup.py:backup_manifest`).
`longhorn-reconcile` stamps the annotation `homelab/tier-since` in the patch that moves a
volume, and `longhorn-backup-health` graces the wait until the tier's first run after that
stamp (`scripts/lib/longhorn_lib/longhorn_backup_health_logic.py:check_tier`), so the wait
does not page. A volume moved in from the daily tier keeps its daily backups as its off-site
copy through the wait. A new volume has none, so the `longhorn-seed` CronJob seeds each
volume in a weekly shard that no usable Backup CR names (`k8s/roles/longhorn-seed/CLAUDE.md`).
The grace for a volume with no Completed backup ends after `NO_COPY_GRACE_S`, however far off
its shard's run is, so a volume that job cannot seed pages.

**A cap denial reads as data loss.** A class-B 403 surfaces as "cannot find … in
backupstore," which is indistinguishable from a missing backup until the caps are checked.

## Governs

No single line. The tier lists, `k3s_longhorn_r2_volumes`, `k3s_longhorn_weekly_volumes` and
`k3s_longhorn_nobackup_volumes`, live in the defaults of the `longhorn-reconcile` role
(`k8s/roles/longhorn-reconcile/defaults/main.yml`). That role's CronJob applies them to
the cluster, so `governs:` is empty. The arm flags `k3s_longhorn_backup_armed` and
`k3s_longhorn_r2_armed`, the RecurringJob schedules and the retain counts live in the defaults of
the `longhorn-backup` role (`k8s/roles/longhorn-backup/defaults/main.yml`), which Flux
applies.
