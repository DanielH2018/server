---
id: "0013"
title: daniel-pi0 on Docker
status: Superseded by ADR-0052
date: 2026-08-01
governs: []
---

# daniel-pi0 on Docker

This record is superseded by
[daniel-pi0 Runs WireGuard Without Docker](0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md).
The Pi still stays out of the cluster, and it runs no Docker. It was called `daniel-pi` until
2026-12-27, and this page's address keeps that name.

## Status

Superseded by that record on 2026-12-22. Accepted on 2026-08-01, with
[k3s Runs the Cluster](0002-k3s-over-docker-compose-for-the-cluster-nodes.md).

## Context

The k3s migration covered `daniel-box` and `daniel-server`. `daniel-pi0` was ruled out of scope on
purpose, so that two platforms would not become permanent by accident.

The Pi ran a few LAN-only utilities: WireGuard, a Docker socket proxy, a metrics viewer, a watchdog
and the monitoring agents. It is a different architecture, it is the WireGuard endpoint that must
stay reachable when the cluster is down, and it is how an operator gets back in when something else
has broken.

## Decision

`daniel-pi0` keeps Docker Compose and stays out of the cluster. It is not a k3s node of any kind.

From 2026-10-28 its Compose services shipped in its host package, `homelab-daniel-pi`, so a merged
change reached the Pi without a hand-run deploy.

## Consequences

**The repo carried two deployment platforms**, and a service's configuration lived in the tree that
deployed it. A Compose service on a cluster node deployed nothing, silently.

**The recovery path does not depend on the thing being recovered.** WireGuard on the Pi keeps remote
access working through a cluster outage. That was the main reason for the exception.

**The Pi's services were bound to the LAN, not routed** through Traefik.

**Docker on the Pi had two traps with no cluster equivalent.** A container could not reach a port
its neighbor published on the same bridge (same-bridge hairpin NAT). Containers could also come up
`Up (healthy)` after a reboot with no network attached.

## Governs

No single line. The decision is expressed by the Pi's inventory entry and its
`compose_services` key, and by the existence of `hosts/components/pi-compose/`, so `governs:`
is empty.
