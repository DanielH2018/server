# vault-mcp — the Obsidian vault as plain markdown, for Claude's vault connector

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=vault-mcp` gates the rollout
- **Images:** `ghcr.io/danielh2018/vault-mcp` (built here), `ghcr.io/vrtmrz/livesync-cli`
  (`vault_mcp_k8s_livesync_cli_image`)
- **Route:** `vault-mcp.<domain>` · `vault-mcp.local.<domain>` (no browser page), no Authelia
- **Claims:** `vault-mcp-db` (no backup (StorageClass longhorn-nobackup)), `vault-mcp-vault`
  (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## Notable

- **`livesync-cli daemon` syncs both ways.** It mirrors livesync's `obsidian` database into
  `/vault` as decrypted markdown, and pushes any change made under `/vault` back to CouchDB
  and every Obsidian device. A file written there is a vault edit.
- **The encryption settings must equal the clients'.** The
  `k8s/roles/vault-mcp/defaults/main.yml:vault_mcp_livesync_settings` map carries them. A
  wrong value leaves the bridge unable to decrypt, or writing documents the clients cannot
  read. The values come from the plugin's E2EE dialog. The two secrets reach `settings.json`
  through the `write-settings` init container, because a raw Flux substitution into JSON
  breaks on a `"` in the passphrase.
- **The pod logs in to CouchDB with livesync's admin password, read from livesync's
  `livesync` Secret.** `OUTSIDE_SECRETS` in the builder declares that key,
  so a `livesync_db_password` rotation rolls this pod too. The entry's
  `depends_on: [livesync]` makes Flux apply livesync first. The passphrase is a SOPS
  manifest of its own (`k8s/roles/vault-mcp/builder.py:passphrase_secret`), because Flux can type
  free text as a non-string.
- **`/vault` is plaintext, so neither claim is backed up.** A backup of the vault belongs on
  `livesync-data`, whose documents are ciphertext.
- **If either volume is lost, empty both together, and never pass
  `--ignore-offline-deletion-limit`.** The daemon rebuilds both from CouchDB only when both start
  empty. `vault-mcp-db` remembers every note the daemon has seen in `/vault`.
  - With only `vault-mcp-vault` lost, the daemon reads each missing note as deleted. Above ten
    notes, or a tenth of the vault if that is more, it exits 1 before it syncs. Its message
    suggests `--ignore-offline-deletion-limit`, which records every one of those deletions and
    sends them to every Obsidian device. Below that limit it records them without asking.
  - With only `vault-mcp-db` lost, the daemon does not stop. It stores every file in `/vault` as
    a new note, so a note that a device changed or deleted meanwhile can conflict or come back.
  - Source: livesync-cli 1.0.57's README, *Start-up stops because many files are missing*, and
    `offlineScanner` in its `livesync-commonlib` 0.11.0. Nobody has tried either loss here.
- **livesync's entry lists `vault-mcp` under `netpol_from`.** Without that fence the
  default-deny baseline drops the bridge's connections to CouchDB. Renaming this role or its
  pod label means moving that entry in the same change.
- **The pod reaches CouchDB, the `.local.` routes and DNS, and no other address**, through the
  `vault-mcp-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  The `.local.` routes carry the JWKS fetch. A new outbound call from either container needs a
  rule in `k8s/roles/vault-mcp/builder.py:outbound`.
- **The `vault-mcp` container serves the vault over MCP on port 8000.** It mounts the vault
  claim read-write, beside the daemon. Its read tools are `search`, `read_note`,
  `list_folder`, `recent_notes` and `backlinks`, and its write tools are `create_note`,
  `append_to_note`, `replace_section` and `move_note`
  (`k8s/roles/vault-mcp/files/vault_server.py`). Each tool is a plain `def`, and
  the MCP SDK runs each sync tool in a worker thread. An `async` tool runs on the event loop,
  where a full-vault walk would stall `/health` past its readiness probe's 1s timeout. The
  image builds from
  `templates/Dockerfile.j2` and runs `files/vault_server.py` as `app.py`.
- **`k8s/roles/vault-mcp/files/vault_notes.py:Vault` owns what Claude may not see.** A path
  segment that starts with `.` is hidden at any depth, whatever the list says. Each
  `k8s/roles/vault-mcp/defaults/main.yml:vault_mcp_exclude_paths` entry hides its folder by
  whole path segments, ignoring case and Unicode normal form. An entry with a `.` or `..`
  segment raises ValueError when `Vault` is built. A hidden path raises the same
  `NoteNotFound` as a missing one, and no walk follows a symlink. Every tool reads through
  `Vault`, so a tool that read `/vault` directly would skip the rule.
- **`NoteNotFound` and `WriteRefused` are the only vault exceptions whose message the client reads.**
  `k8s/roles/homelab-mcp/files/refusing_server.py:RefusingServer`, which this image carries,
  reports those two types. Any other exception gives the client the tool's name alone and logs
  a traceback, so a new kind of refusal raises one of the two.
- **Two writes add text, two change it, and the daemon pushes each to every device.**
  `k8s/roles/vault-mcp/files/vault_notes.py:Vault.create_note` refuses an existing note, a hidden or excluded path, a path through a
  symlink, a character Obsidian refuses in a name, and a segment that differs from an existing
  entry only by case, which a case-insensitive phone would merge.
  `k8s/roles/vault-mcp/files/vault_notes.py:Vault.append_to_note`
  appends in place to an existing visible note.
  `k8s/roles/vault-mcp/files/vault_notes.py:Vault.replace_section` replaces the text under one
  heading and returns what it replaced. It refuses a heading that matches no section or
  several, and it ignores headings in frontmatter and code fences.
  `k8s/roles/vault-mcp/files/vault_notes.py:Vault.move_note` checks the destination as
  `create_note` does, renames the file, then rewrites each visible body link the move broke.
  It leaves links in frontmatter, code fences and hidden notes as written. No write stages a
  temporary file under `/vault`, because the daemon would push it as a note. No tool deletes a
  note or overwrites a whole one, by ADR-0049. A device's LiveSync history undoes a bad write
  only to a version that device had already downloaded, and ADR-0049 has the test. The tools'
  MCP annotations mark the reads read-only, the two adding writes non-destructive, and
  `replace_section` and `move_note` destructive, so a client's approval prompt can tell them
  apart.
- **The server refuses to start without `VAULT_MCP_EXCLUDE_PATHS`.** An unset variable
  would show the excluded folders, so
  `k8s/roles/vault-mcp/files/vault_notes.py:exclude_paths_from_env` exits. An empty value
  hides no folder and logs a warning.
- **The route is `vault-mcp.<domain>`, with no Authelia middleware, and the app enforces
  OAuth.** claude.ai's custom connector cannot pass forward-auth, so it signs in through
  Authelia's `vault-mcp` OIDC client (`k8s/roles/authelia/templates/config/configuration.yml.j2`)
  with 2FA, and sends the RS256 access token Authelia issues.
  `k8s/roles/vault-mcp/files/oauth_resource.py:ResourceServer` checks each token's signature
  against Authelia's JWKS, its `typ`, issuer, audience, its `client_id` (`vault-mcp`) and its
  `exp`, `nbf` and `iat`, allowing 60 seconds of clock skew. Last, it checks that the token's
  `sub` equals `k8s/roles/vault-mcp/defaults/main.yml:vault_mcp_operator_sub`, the operator's
  Authelia `sub`. That pin backs up Authelia's `vault_mcp` authorization policy: a policy edit
  that admitted another user still leaves that user's token refused. A refused `sub` logs one
  "sub mismatch" warning that names the presented `sub` by length and hash only. The `sub` is
  Authelia's opaque per-user ID (`user_opaque_identifier`), not the username, and a wrong pin
  answers every request with 401. Any error during the check refuses the token. A request without a valid token gets 401 with the `WWW-Authenticate` challenge
  that names the protected-resource metadata, which the app serves at
  `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-protected-resource`.
  The challenge carries `error="invalid_token"` only when the request sent a bearer token.
- **The public route admits only Anthropic's egress, by ADR-0050.** The
  `vault-mcp-anthropic-only` ipAllowList (`k8s/roles/vault-mcp/builder.py:anthropic_allowlist`) admits
  `k8s/roles/vault-mcp/defaults/main.yml:vault_mcp_connector_sources`, Anthropic's published
  outbound ranges, and Traefik answers 403 to any other source. It reads the client
  `cloudflare-realip` wrote (`ipStrategy.depth: 1`); without that it would match the
  Cloudflare edge and refuse every call. Every user's connector shares those ranges, so the
  `sub` pin still decides who gets in. The `.local.` route carries no list, because blackbox
  probes it from the pod CIDR, so test the app there: a `curl` to the public name from home
  gets 403. `tests/services/apps/test_vault_mcp_route_allowlist.py` holds the must-admit and
  must-refuse table.
- **Only a GET of `/health`, `/health/jwks` or either metadata path passes without a token.**
  The match is exact, so `/health/`, `/HEALTH` and `/health/../mcp` get the 401 too.
  `k8s/roles/vault-mcp/tests/test_vault_server.py` drives the real ASGI app over these paths.
- **To cut claude.ai off for good, rotate `authelia_oidc_hmac_secret`
  (`docs/deploy/secret-rotation.md`).** Every refresh token then stops verifying. Setting
  `authelia_k8s_vault_mcp_client: false` in `k8s/roles/authelia/defaults/main.yml` only
  suspends the grants: they work again when the switch is turned back on within their 7d idle
  lifespan. Either way, an access token already issued stays valid for up to its 1h lifespan,
  because this server checks tokens offline against the JWKS and does not introspect. Without
  either, a connector that keeps refreshing never signs in again
  (`k8s/roles/authelia/CLAUDE.md`).
- **`k8s/vars.yml:vault_mcp_connector_url` is the one copy of the connector URL.** It is the
  metadata's `resource`, the `aud` every token must hold, and the Authelia client's only
  `audience`. claude.ai sends it as the RFC 8707 `resource`, and Authelia grants only an
  audience the client lists, so the URL the connector is added with must equal it exactly.
- **`k8s/vars.yml:authelia_public_url` is the one copy of the issuer.** Authelia names it as
  the public session cookie's `authelia_url`, which makes it the OIDC issuer, and the
  deployment passes it as `VAULT_MCP_ISSUER`, every token's required `iss`.
  `k8s/roles/vault-mcp/tests/test_oauth_resource.py::test_the_server_and_authelia_take_the_issuer_from_one_variable`
  renders both with another value and fails when either stops reading it.
- **Claude Code does not sign in to this connector, by the operator's ruling.**
  Claude Code redirects to a loopback address on a random port, and the
  `vault-mcp` client registers only claude.ai's callback. Register no loopback redirect and
  no second client for it.
- **A background thread fetches the JWKS from `auth.local.<domain>`, through Traefik.**
  `k8s/roles/vault-mcp/files/oauth_resource.py:SigningKeys` fetches every 5 minutes, and early
  on an unknown `kid`, with 30 seconds after each fetch before the next. A token check reads
  the last fetched keys and never waits on Authelia, so an outage leaves `/health` and request
  latency alone. A failed fetch keeps the old keys. The log names an unknown `kid` by length
  and hash only, because a caller writes it.
- **An authenticated request answered 400 logs one warning.** The warning names whether the
  request sent `Mcp-Session-Id`, its `Accept`, `Content-Type` and `MCP-Protocol-Version`, its
  JSON-RPC method and the first line of the MCP SDK's reason. It never logs the body or the
  token (`k8s/roles/vault-mcp/files/vault_server.py:_LogBadRequests`). The SDK answers a
  non-`initialize` POST without `Mcp-Session-Id` with 400 "Missing session ID"
  (`k8s/roles/vault-mcp/tests/test_vault_server.py::test_a_400_logs_the_transport_headers_and_method_but_not_the_token`).
- **The server refuses to start without `VAULT_MCP_RESOURCE_URL`, `VAULT_MCP_ISSUER`,
  `VAULT_MCP_JWKS_URL` or `VAULT_MCP_OPERATOR_SUB`**, because no token could pass.
- **A daemon that keeps exiting takes the MCP server out of its Service, on purpose.** A pod is
  Ready only while every container in it runs. Without the daemon the server would answer from a
  stale or part-empty `/vault` and accept writes that reach no device. `K8sContainerCrashLooping`
  reports the daemon by its restart count, so do not wrap it in
  `scripts/renderer/builders/workload.py:restart_in_place`, which holds that count at 0.
- **The daemon has no probes; the server has two, and blackbox probes its route.** The daemon
  serves nothing, so a crash shows as a restart. The server's readiness probe calls `/health`,
  which the OAuth check exempts. blackbox-extra's `http_401` target calls `/mcp` on the LAN
  name and expects the 401, which proves the route reaches the app and the app refuses an
  unauthenticated call. Its `http_2xx` target calls `/health/jwks`, which answers 503 once
  the last successful JWKS fetch is 15 minutes old, so a broken fetch fires `ExtraProbeFailed`.
- **The decisions are in
  `docs/adr/0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md`,
  `docs/adr/0047-the-vault-connector-may-add-notes-but-not-change-them.md`,
  `docs/adr/0049-the-vault-connector-may-replace-a-section-and-move-a-note.md` and
  `docs/adr/0050-the-vault-connector-route-admits-only-anthropics-egress.md`.** A delete
  tool, or one that overwrites a whole note, needs a new ruling from the operator.
- **No CrowdSec allowlist covers claude.ai.** Anthropic's ranges are shared by every user's
  connectors. A connector sends one unauthenticated request per sign-in, then a few metadata
  reads, so the first live sign-in is the check that CrowdSec and Cloudflare let it through.
- **The connector signs in as a public client, with no secret.** The operator
  ruled so (`k8s/roles/authelia/CLAUDE.md`, *OIDC clients*).
  To add the connector on claude.ai, give the Client ID `vault-mcp` and leave the secret blank.
  The consent click is then the guard against an attacker-started sign-in, because PKCE
  protects only a flow the real client started. The pinned operator `sub` refuses another
  user's token at the vault. Approvals are not limited to known networks, because
  Authelia sees every approval through Cloudflare as the home's public address.
- **The route takes no static bearer token.** A client that sends one gets 401 and signs
  in through OAuth.
- **A secret inside a structured file is inserted by code that escapes it.** Flux pastes a
  value's raw text, so the `write-settings` init container builds `settings.json` with
  `JSON.stringify`.
- **The daemon restarts until netpol-baseline applies.** netpol-baseline applies after every
  other tag, so on first start the pod runs before its fence exists. It failed initial
  replication three times, then synced.

## Editing

- Manifests: `builder.py`. The Service and the IngressRoutes are the shared shapes of
  `scripts/renderer/builders/edge.py`, off the containers_list entry. The allowlist reaches
  the public IngressRoute only, through `public_middlewares`.
- Image pins, Renovate stance, resources, uid, the exclude list and the livesync-cli settings:
  `defaults/main.yml`.
- App: `files/vault_notes.py` and `files/oauth_resource.py` (tests in `tests/`), and the MCP
  wiring in `files/vault_server.py`. Image: `templates/Dockerfile.j2`.
