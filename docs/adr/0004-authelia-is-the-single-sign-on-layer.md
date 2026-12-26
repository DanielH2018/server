---
id: "0004"
title: Authelia for Every Login
status: Superseded by ADR-0045
date: 2026-08-01
governs: []
---

# Authelia for Every Login

This record is superseded by
[Services Need a Login by Default](0045-a-routed-service-is-gated-unless-it-records-why-not.md).
Authelia stays the single sign-on layer, and a routed service is behind it unless its entry says
why not.

## Status

Superseded by that record. Accepted on 2026-08-01.

## Context

Most services had no authentication of their own or a weak per-app login, and there were too many
for per-app accounts. Traefik supports forward-auth as a middleware
([Traefik as the Web Entry Point](0005-traefik-is-the-edge-with-ingressroute-crds.md)), so a gate at
the edge costs one reference per route and asks nothing of the application behind it. Authelia also
provides OIDC, so a service that can speak it gets real identity rather than a proxy header.

## Decision

Authelia is the SSO layer. A route opted in through `use_authelia: true` on its inventory entry.
[Services Need a Login by Default](0045-a-routed-service-is-gated-unless-it-records-why-not.md)
replaced the opt-in with an opt-out, `auth_exempt: <reason>`.

Because everything else depends on it, Authelia is denylisted from auto-deploy. A failed deploy of
the gate locks out everything behind it, including the tools needed to fix it.

## Consequences

**A 302 proves the edge is up and nothing about the backend.** The redirect fires in the middleware
before Traefik proxies, so a health check that accepts a 302 checks Authelia, not the service.

**Authelia is a single point of failure for access.** Accepted, and mitigated by keeping it off the
auto-deploy path rather than by adding a bypass.

**A service that needs an unauthenticated path needs a second route.** A caller with no session does
not fail loudly against the gate: it gets a redirect and keeps reporting success. Each such route is
on an allow-list with a written reason.

**A sidecar inherits its pod's network identity.** The CrowdSec agent inside the Authelia pod
arrives at other services as `app=authelia`.

**Its storage encryption key is a pinned secret.** Rotating it is a documented DANGER procedure, not
part of the automatic rotation tier.

## Governs

No single line. `governs:` is empty; the decision is expressed by `use_authelia` in the
inventory and by the middleware the route macro attaches.
