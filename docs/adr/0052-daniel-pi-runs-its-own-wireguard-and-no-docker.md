---
id: "0052"
title: daniel-pi0 Runs WireGuard Without Docker
status: Accepted
date: 2026-12-22
governs: []
---

# daniel-pi0 Runs WireGuard Without Docker

daniel-pi0 runs the backup VPN with the kernel's WireGuard and no Docker. This is in force today. It
supersedes [daniel-pi0 on Docker](0013-daniel-pi-stays-on-docker.md) and keeps that record's other
half: the Pi is not a k3s node.

## Status

Accepted on 2026-12-22.

## What changed since

- **The host was called `daniel-pi` until 2026-12-27.** This page's address keeps the old name, so
  that links to it still work.
- **All the repo's steps are done.** Two parts are the operator's, by hand. The package cannot
  uninstall the engine, because the updater installs with `--no-remove`, so the operator purges
  Docker from the Pi. Flux never prunes a claim, so the operator also deletes `pi-peer-backup-data`
  and its backups, which hold the old copies of the keys.

## Context

[daniel-pi0 on Docker](0013-daniel-pi-stays-on-docker.md) kept Docker on the Pi for a set of small
services. By 2026-12-22 the metrics viewer, the node exporter and the log shipper had left it. One
service was left, the backup VPN in the wg-easy container, beside autoheal and a socket proxy that
exist to restart that container.

- **The machine is short of memory.** It has 452 MB, with about 290 MB in swap on that day.
  wg-easy's web page held 67 MB and Docker's own programs about 70 MB.
- **The Pi is the only Docker host.** The Compose renderer, its checks, the engine's upgrade path
  and the autoheal service all exist for this one container.
- **The peer keys had no copy in git.** They lived in the container's data directory, so a cluster
  job pulled them every night, and a rebuilt Pi got them back by hand.

## Decision

The `pi-wireguard` component runs the backup VPN with the kernel's WireGuard, as
`homelab-wireguard.service`. The server's private key and the device list are two secrets, each in
its own file, and the Pi decrypts them itself. The keys, the port and the tunnel's address stay as
they were, so no device needs a new config.

Docker left the Pi in steps, each landing apart from the next:

1. The component shipped switched off, beside the running container.
1. The operator switched the VPN over with a timed way back, and connected a phone from outside the
   LAN.
1. The service started at boot, and the container left the package.
1. The engine, autoheal, the socket proxy and the repo's Compose tooling went.
1. The nightly key copy went, once the encrypted secrets had rebuilt a working config from nothing.

`daniel-pi0` stays out of the cluster. Its VPN has to work when the cluster is down.

## Consequences

**There is no web page for the backup VPN.** Adding a device means making its keys on a command line
and changing the encrypted device list. The cluster's wg-easy keeps its page. The operator accepted
this.

**A rebuilt Pi gets its VPN back with its package.** It needs its age key and no restore of the peer
keys.

**The firewall and the routing are the component's.** Docker opened the port and forwarded the
traffic outside `ufw`. A host service gets neither, so the component declares the `ufw` rule, and
its config adds the forwarding and address translation rules.

**`wg-quick` runs under Ubuntu's AppArmor profile.** The profile reads configs under
`/etc/wireguard` only and judges a symlink by its target. The component adds the rendered file's
path to the profile.

**The two options that lost.** Joining the Pi to the cluster would take the backup VPN down with the
cluster. Keeping Docker for the web page alone would keep nearly all of the tooling.

## Governs

No single line. The decision is expressed by `hosts/components/pi-wireguard/`, so `governs:` is
empty.
