---
id: "0050"
title: The vault connector's public route admits only Anthropic's egress
status: Accepted
date: 2026-12-10
governs:
  - "k8s/roles/vault-mcp/templates/anthropic-allowlist.yaml.j2#DECIDED: the public route admits only Anthropic's egress"
---

# ADR-0050: The vault connector's public route admits only Anthropic's egress

## Status

Accepted on 2026-12-10. The operator asked that the vault connector serve only their own
claude.ai client, and approved this design that day, admitting both of Anthropic's published
outbound ranges.

## Context

[ADR-0043](0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md) put the vault on a
public route with no Authelia middleware, because claude.ai's connector cannot pass
forward-auth. The app checks every token itself: Authelia's signature, the `vault-mcp`
client and the operator's pinned `sub`. Any internet address could still reach the app and
spend its token check, and a stolen token worked from anywhere for its one-hour lifetime.

The connector's calls come from Anthropic's servers, not the operator's device. Anthropic
publishes the ranges it calls out from for MCP tool calls
(<https://platform.claude.com/docs/en/api/ip-addresses>), and every user's connector shares
them. So no network rule can tell the operator's connector apart from another user's: the
`sub` pin stays the identity check. Over the 30 days before this decision, Loki recorded every
public request to the route from `160.79.0.0/16`, the unauthenticated request that starts each
sign-in included, apart from hand-made test requests from the home address. The sign-in
itself runs on `auth.<domain>` in the operator's browser and never touches this route.

The public host sits behind Cloudflare, so Traefik's TCP peer is a Cloudflare edge.
`cloudflare-realip` writes the client Cloudflare reports into X-Forwarded-For, and only
Cloudflare can connect to a public host, which requires its origin-pull client certificate.

## Decision

A Traefik `ipAllowList`, `vault-mcp-anthropic-only`, admits only
`k8s/roles/vault-mcp/defaults/main.yml:vault_mcp_connector_sources` on the public host. It
reads the rightmost X-Forwarded-For entry (`ipStrategy.depth: 1`). The `.local.` host
carries no list: the `blackbox-extra` prober calls it from the pod CIDR, and only the LAN reaches it. The
ingress macro's `public_middlewares` argument, and `edge.py:ingressroutes`'s twin of it,
attach a middleware to the public host only.

## Consequences

- A stolen token is useless outside Anthropic's ranges. Traefik answers 403 before the app
  runs.
- If Anthropic moves its egress outside the listed ranges, the connector gets 403 and stops
  working until `vault_mcp_connector_sources` follows. Anthropic's page commits to announcing
  a change to the ranges before it happens.
- A hand-made `curl` against the public name from home now gets 403. Test the app on the
  `.local.` name.
- Reversing this means deleting the Middleware and the `public_middlewares` argument in the
  role's IngressRoute template. No data is at stake.

## Governs

- `k8s/roles/vault-mcp/templates/anthropic-allowlist.yaml.j2`, the `DECIDED:` marker on the
  allowlist Middleware.
