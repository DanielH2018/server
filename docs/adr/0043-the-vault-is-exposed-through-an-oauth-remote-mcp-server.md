---
id: "0043"
title: The vault is exposed to Claude through an OAuth-protected remote MCP server, read-only
status: Accepted
date: 2026-11-28
governs: []
---

# ADR-0043: The vault is exposed to Claude through an OAuth-protected remote MCP server, read-only

## Status

Accepted on 2026-11-28. Slices 0 to 3 of the vault connector are built. The operator ruled the
same day that the connector starts read-only and may gain write access later. Slice 4
([#10535](https://github.com/DanielH2018/server/issues/10535), edits with no delete) is
deferred, not rejected. On 2026-12-04 the operator ruled to add writes in two steps, and
[ADR-0047](0047-the-vault-connector-may-add-notes-but-not-change-them.md) supersedes the
read-only server below with append-only writes. The `livesync-data` claim is on the weekly B2 tier
([#10532](https://github.com/DanielH2018/server/issues/10532)).

Amended on 2026-12-04. The operator ruled on 2026-12-02 to drop the network limit on consent
approvals that [#10722](https://github.com/DanielH2018/server/issues/10722) proposed, so the
*Consequences* bullet on the consent click no longer promises that follow-up. The decision is
unchanged. Authelia sees every approval, including the operator's own and WireGuard peers', as the
home's public address, so a network rule would deny every consent. The consent click and the
[#10721](https://github.com/DanielH2018/server/issues/10721) `sub` pin remain the guards.

The plan this record replaces is
[archived](../archive/obsidian-vault-connector-plan.md). The role's traps are in
`k8s/roles/vault-mcp/CLAUDE.md`.

## Context

Claude should search and read the Obsidian vault from every Claude surface: Claude Duet,
claude.ai, the mobile app, Desktop and Claude Code. The vault syncs between devices through
the LiveSync plugin and a CouchDB database, with end-to-end encryption, so the server holds
only ciphertext.

## Decision

One remote MCP server exposes the vault, added once as a claude.ai custom connector. Five
choices shape it.

- **A remote connector, not a desktop route.** Duet runs on a cloud VM and carries over the
  connected apps of the user's Claude account
  ([Introducing Claude Duet](https://claude.com/blog/claude-duet)). A route tied to a desktop,
  such as Obsidian's Local REST API plugin or a local filesystem MCP, cannot be reached while
  the laptop sleeps. claude.ai's connectors reach a server from Anthropic's range
  `160.79.104.0/21`, over public HTTPS on port 443.
- **`livesync-cli daemon` over `livesync-bridge`.** `livesync-cli` comes from the LiveSync
  plugin's own repository, reuses the plugin's sync core (E2EE, conflict handling) and
  publishes `ghcr.io/vrtmrz/livesync-cli`. `vrtmrz/livesync-bridge` calls itself unreleased
  and has open data-loss issues: deletions that never reach CouchDB, late chunks dropped for
  good, and silent stalls.
- **An in-repo FastMCP server.** It is a small Python server built as a custom image, the way
  `k8s/roles/homelab-mcp/` builds its own. The remote-capable Obsidian MCP servers found had
  one to three stars, and the popular ones need a running Obsidian app.
- **A static Authelia OIDC client, with JWT access tokens checked against Authelia's JWKS.**
  Authelia has no Dynamic Client Registration, and claude.ai's "Use your own OAuth client"
  option makes one unnecessary. The route carries no Authelia forward-auth middleware, because
  claude.ai's connector cannot pass it, so the app enforces OAuth itself.
- **The plaintext mirror is unbacked and the ciphertext is backed up.** The vault keeps
  LiveSync's end-to-end encryption, and the daemon holds the passphrase, so `/vault` is
  plaintext. A backup of `/vault` would put the decrypted vault on B2. `livesync-data` holds
  only ciphertext, so it is the copy that goes on the weekly tier.

The server is read-only. The `vault-mcp` container mounts the vault claim with
`readOnly: true`, so no tool can write a note. The server also hides every path segment that
starts with `.` and each entry of `vault_mcp_exclude_paths`, which the operator ruled on
2026-11-28.

```text
Obsidian devices --LiveSync--> livesync (CouchDB :5984)
                                   ^  netpol_from: vault-mcp
pod vault-mcp --+-- livesync-cli daemon --> /vault (plaintext, no backup)
                |                           /data  (PouchDB, no backup)
                +-- vault-mcp (FastMCP, Streamable HTTP :8000)
                                   |
        Traefik public route, no Authelia middleware;
        the app enforces OAuth and serves /.well-known/oauth-protected-resource
                                   |
         claude.ai custom connector (static client, Authelia 2FA)
```

## Consequences

- **Writes need a second decision.** Slice 4 adds write tools. The daemon already syncs both
  ways, so a file written under `/vault` becomes a vault edit on every device. The read-only
  mount is the control that slice 4 would change.
- **The public route trusts the app's token check.** The server checks each token offline
  against the JWKS, so an issued access token stays valid for up to its lifespan after the
  client is cut off.
- **CrowdSec gets no allowlist for Anthropic's range.** `160.79.104.0/21` is shared by every
  claude.ai user's connectors, and the trusted-remote whitelist keeps to `/32` exits.
- **Two open PRs that add a secret always conflict.** SOPS keeps one MAC over the whole of
  `secrets/secrets.yml`, so git cannot merge two such edits even when their keys differ.
- **The plaintext lives in a PVC without a backup.** A lost `vault-mcp-vault` claim rebuilds
  from CouchDB once `vault-mcp-db` is emptied with it (`k8s/roles/vault-mcp/CLAUDE.md`), and a lost
  CouchDB rebuilds from an Obsidian device.
- **The static client is public, with no secret.** As a confidential client, claude.ai's token
  calls failed, although the stored secret validated against its digest. Authelia answered "The
  provided client secret did not match the registered client secret." The operator ruled on
  2026-11-28 to make the client public. A dynamic-registration proxy would be no stronger.
  `k8s/roles/authelia/CLAUDE.md` (*OIDC clients*) holds the evidence.
- **The consent click guards against an attacker-started sign-in.** S256 PKCE protects only a
  flow the real client started, because in a flow an attacker starts, the attacker holds the
  verifier. An approved attacker-started flow, plus a leak of the callback URL within the
  code's 1-minute lifespan, yields a token at Authelia's public token endpoint. With a
  remembered 2FA session, the consent click is the only guard, so the consent page's client
  name tells the operator to approve only a sign-in they started just now. The server pins the
  operator's `sub` ([#10721](https://github.com/DanielH2018/server/issues/10721)), which
  refuses another user's token but not a tricked approval by the operator. Follow-up
  [#10722](https://github.com/DanielH2018/server/issues/10722) (limit approvals to known
  networks) adds a guard against that.
- **A stolen grant is bounded and visible.** A refresh token idles out after 7 days. The
  provider rotates it on every refresh and revokes the whole grant on reuse, so a theft shows up
  as the connector suddenly needing a fresh sign-in. The `authelia_k8s_vault_mcp_client` switch
  only suspends grants. Rotating `authelia_oidc_hmac_secret` revokes them for good.

The remaining traps the build hit are in `k8s/roles/vault-mcp/CLAUDE.md`.

## Governs

No `# DECIDED:` marker carries this record. The decisions are spread over the role's
templates and defaults, and `k8s/roles/vault-mcp/CLAUDE.md` names each.
