---
id: "0008"
title: 16 MiB Longhorn Blocks
status: Accepted
date: 2026-08-16
governs: []
---

# 16 MiB Longhorn Blocks

A new Longhorn volume uses 16 MiB backup blocks. An older volume keeps the size it was created
with. The decision holds.

## Status

Accepted on 2026-08-16, and only partly applied: see *Consequences*.

## Context

Longhorn's default 2 MiB block size sets how many objects a backup writes, a restore reads and a
prune lists. Every part of the B2 bill is counted in transactions, so block size multiplies all of
them.

This came up while fitting usage inside caps the operator had declined to raise
([Daily Backups to R2, Weekly to B2](0007-backup-tiering-r2-daily-b2-weekly.md)). Cadence and
exclusions cut how often and how much is written. Block size cuts the cost of what is still written.

`volumeSize` must be a multiple of the block size, and **the block size cannot change once a volume
exists**.

## Decision

New Longhorn volumes are created with 16 MiB blocks. A volume keeps the size it was created with
unless it is deliberately recreated.

## Consequences

**It binds new volumes only.** Any statement that "the homelab uses 16 MiB blocks" is wrong.

**Four volumes on the daily R2 tier stay at 2 MiB on purpose:** `authelia-config`,
`home-assistant-config`, `traefik-acme` and `zigbee2mqtt-data`. That tier is small and its cost is
not bound by transactions, so recreating them would buy nothing.

**A migrated volume needs a relabel step**, which is easy to omit and leaves the volume outside its
tier's RecurringJob.

**PVC sizes must be multiples of the block size**, and the deploy rejects the rest.
`tests/longhorn/test_pvc_sizes_match_block_size.py` guards it, because two block sizes coexist and
the right multiple depends on the volume.

## Governs

No single line. `governs:` is empty; the value lives in the Longhorn StorageClass parameters.
