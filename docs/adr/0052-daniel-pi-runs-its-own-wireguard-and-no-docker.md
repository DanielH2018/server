---
id: "0052"
title: daniel-pi runs its own WireGuard and no Docker, and stays out of the cluster
status: Accepted
date: 2026-12-22
governs: []
---

# ADR-0052: daniel-pi runs its own WireGuard and no Docker, and stays out of the cluster

## Status

Accepted. The operator decided it on 2026-12-22: "You can take it off docker completely." It
supersedes [ADR-0013](0013-daniel-pi-stays-on-docker.md). It keeps that record's other half: the
Pi is not a k3s node.

The five steps below are carried out in this repo. Two parts are the operator's, by hand. The
package cannot uninstall the engine, because the updater installs with `--no-remove`, so the
operator purges Docker from the Pi. Flux never prunes a claim, so the operator also deletes
`pi-peer-backup-data` and its backups, which hold the old copies of the keys.

## Context

ADR-0013 kept Docker on the Pi for a set of small services. By 2026-12-22 the metrics viewer, the
node exporter and the log shipper had left it. One service was left, the backup VPN in the
wg-easy container, beside autoheal and a socket proxy that exist to restart that container.

- **The machine is short of memory.** It has 452 MB, with about 290 MB in swap on that day.
  wg-easy's web page held 67 MB and Docker's own programs about 70 MB.
- **The Pi is the only Docker host.** The Compose renderer, its checks, the engine's upgrade path
  and the autoheal service all exist for this one container.
- **The peer keys had no copy in git.** They lived in the container's data directory, so a
  cluster job pulled them every night, and a rebuilt Pi got them back by hand.

## Decision

The `pi-wireguard` component runs the backup VPN with the kernel's WireGuard, as
`homelab-wireguard.service`. The server's private key and the device list are two secrets, each in
its own file, and the Pi decrypts them itself. The keys, the port and the tunnel's address stay as
they were, so no device needs a new config.

Docker leaves the Pi in steps, and each one lands apart from the next:

1. The component ships switched off, beside the running container.
2. The operator switches the VPN over with a timed way back, and connects a phone from outside
   the LAN.
3. The service starts at boot, and the container leaves the package. Docker stays installed.
4. A week later the engine, autoheal, the socket proxy and the repo's Compose tooling go.
5. Once the encrypted secrets have rebuilt a working config from nothing, the nightly key copy
   goes.

`daniel-pi` stays out of the cluster. Its VPN has to work when the cluster is down.

## Consequences

**There is no web page for the backup VPN.** Adding a device means making its keys on a command
line and changing the encrypted device list. The cluster's wg-easy keeps its page. The operator
accepted this.

**A rebuilt Pi gets its VPN back with its package.** It needs its age key and no restore of the
peer keys.

**The firewall and the routing are the component's.** Docker opened the port and forwarded the
traffic outside `ufw`. A host service gets neither, so the component declares the `ufw` rule, and
its config adds the forwarding and address translation rules.

**`wg-quick` runs under Ubuntu's AppArmor profile.** The profile reads configs under
`/etc/wireguard` only and judges a symlink by its target. The component adds the rendered file's
path to the profile.

**The two options that lost.** Joining the Pi to the cluster would take the backup VPN down with
the cluster. Keeping Docker for the web page alone would keep nearly all of the tooling.

## Governs

No single line. The decision is expressed by `hosts/components/pi-wireguard/`, so `governs:` is
empty.
