---
id: "0045"
title: Services Need a Login by Default
status: Accepted
date: 2026-12-02
governs:
  - "scripts/lib/container_entry.py#a routed entry is gated unless it records why not"
---

# Services Need a Login by Default

Every routed service needs an Authelia login unless its entry says why not. This is in force today.
It supersedes [Authelia for Every Login](0004-authelia-is-the-single-sign-on-layer.md).

## Status

Accepted on 2026-12-02.

## What changed since

- 2026-12-25: daniel-pi0 runs no Docker, so its own service list and its `use_authelia` key are
  gone ([daniel-pi0 Runs WireGuard Without Docker](0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md)).

## Context

The superseded record made Authelia the SSO layer, enforced at the edge by a forward-auth middleware
that the shared route macro attached when an entry set `use_authelia: true`. On 2026-12-02 that flag
sat on 42 `containers_list` entries, 31 true and 11 false.

The flag was a required decision in practice: the strict undefined handling of the renderer failed
the render of a routed entry that omitted it. The opt-out carried no reason, though. Three of the
false entries had none written anywhere, and the others had one only as a YAML comment that no check
read. Two role templates also passed a literal `false` to the macro and ignored their entry. Every
reader outside the renderer, from the deploy ordering to the generated docs, read the raw key on its
own.

The operator asked for the safe design to be the default, with a deliberate opt-out.

## Decision

Authelia is the SSO layer, enforced at the edge. An entry with a `hostname` is routed, and a routed
entry is gated unless it carries `auth_exempt: <reason>`, a non-empty string saying why the route
serves without the gate. A gated entry declares its `auth_tier`.
`scripts/lib/container_entry.py:gated` is the one definition, and the route macro, the deploy
ordering, the access rules and the docs generators all read it. The macro takes no argument that
turns the gate off.

Because everything else depends on it, Authelia stays denylisted from auto-deploy: a failed deploy
of the gate locks out access to everything behind it, including the tools needed to fix it.

## Consequences

**A new routed service is gated before anyone decides anything.** Its entry fails the render until
it names an `auth_tier`, and serving it open takes a written reason on the entry.
`scripts/dev/new_k8s_service.py` writes `two_factor` when no tier is named.

**Every opt-out says why, where the entry lives.** The `auth_exempt` entries carry their reasons in
`k8s/services.yml`, so a reviewer reads the reason beside the route it governs.

**A 302 proves the edge is up and nothing about the backend.** The redirect fires in the middleware
before Traefik proxies, so any health check that accepts a 302 is checking Authelia, not the
service.

**Authelia is a single point of failure for access.** Accepted, and mitigated by keeping it off the
auto-deploy path rather than by adding a bypass.

**A service that needs an unauthenticated path needs a second route.** Session-less callers do not
fail loudly against a forward-auth gate: they get a redirect and keep reporting success. Those paths
are separate IngressRoute documents.
`tests/k8s/edge/test_route_gates.py::test_every_served_route_carries_forward_auth_or_a_reason` reads
every router Traefik serves and fails on one without the middleware or a recorded reason.

## Governs

`scripts/lib/container_entry.py:DECIDED: a routed entry is gated unless it records why not`
marks `gated`.
