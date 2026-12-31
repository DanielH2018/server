---
id: "0005"
title: Traefik as the Web Entry Point
status: Accepted
date: 2026-08-01
governs: []
---

# Traefik as the Web Entry Point

Traefik is the only web entry point, and each route is an `IngressRoute` object that a shared
builder function writes. The decision holds.

## Status

Accepted on 2026-08-01.

## Context

Under Docker, Traefik discovered services through container labels. A cluster has no Docker labels,
so every route had to be written again. k3s also ships Traefik, so keeping it avoided swapping the
edge and the orchestrator in the same move.

The choice was between plain Kubernetes `Ingress` objects and Traefik's `IngressRoute` CRD. The host
rule, entrypoint, TLS resolver, service port, rate limit and forward-auth all map onto
`IngressRoute` directly, and onto `Ingress` only through provider-specific annotations. About 33
services needed a route, so the cost per route mattered more than the abstraction.

## Decision

Traefik is the edge. Routes are `IngressRoute` CRDs, written by one builder function
(`scripts/renderer/builders/edge.py:ingressroutes`), so a service's route is one call.

It writes the `.local.` route and attaches a rate limit to every route. A role's default routes add
a public one when `k8s_public_route` is on and the service's entry does not set
`public_route: false` (`edge.py:default_ingressroutes`).

## Consequences

**IngressRoute is a CRD, so ordering matters.** A route applied before the CRD exists fails. The
renderer makes every role that renders a Traefik object depend on traefik
(`scripts/renderer/renderer_lib/ordering.py`).

**An `https` route with no `tls:` block never matches.** Traefik treats it as a non-TLS router. It
applies cleanly, `kubectl get` shows it and Traefik logs nothing, while the request falls through to
another router. A test fails any such route.

**The TLS block is explicit rather than inherited from the TLSStore default.** Omitting it makes
Traefik request a certificate per literal host rule, and the rate-limit arithmetic no longer holds.

**The absent host rule is the guard, not DNS.** The Cloudflare wildcard resolves any name. A service
is LAN-only because no public rule was written for it.

**NetworkPolicy sees pod ports, not service ports.** Traefik's 80 and 443 are really 8000 and 8443,
and fencing the wrong pair denies every in-cluster caller.

**CRD mistakes are caught before a merge.** The render check validates each CRD object against the
schema vendored from its definition (`scripts/validate/render_lib/k8s.py`).

## Governs

No single line. `governs:` is empty; the decision is expressed by the shared macro.
