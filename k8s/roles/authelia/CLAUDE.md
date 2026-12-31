# authelia — SSO / forward-auth for the cluster

Authelia guards most public routes as a Traefik forward-auth middleware. The second factors, the
redis incident, the notifier's history and the OIDC derivations are in
`docs/edge/authelia-sessions-and-crowdsec-init.md`; how the CrowdSec sidecar starts is in
`docs/edge/crowdsec-waf-record.md`.

`builder.py` renders the role's manifests (`docs/deploy/homelab-render.md`, *A role's builder*).
`configuration.yml` and `users_database.yml` stay Jinja templates under `templates/config/`, which
the builder embeds in the `authelia-config` Secret.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=authelia` gates the rollout
- **Images:** `ghcr.io/danielh2018/crowdsec` (built by crowdsec), `authelia/authelia`
  (`authelia_k8s_image`), `redis` (`authelia_k8s_redis_image`)
- **Route:** `auth.<domain>` · `auth.local.<domain>`, no Authelia
- **Claims:** `authelia-config` (daily -> R2), `authelia-redis-data` (no backup (StorageClass
  longhorn-nobackup))
<!-- /generated_from -->

## Four boot-breaking traps: `disable_startup_check` level, `{{`, cookie order, redirect URL

- **`disable_startup_check: true` is deliberate, and it belongs to `notifier`, not to
  `notifier.smtp`** — one level deeper is valid YAML that renders and lints clean and then fails to
  boot. Authelia probes SMTP at boot and refuses to start when that fails, which under `Recreate`
  takes SSO down for the fleet. The `DECIDED:` marker sits at the line. ENFORCED:
  `tests/services/alertmanager/test_smtp_wiring.py`.
- **With OIDC on, the config file is a Go template, so it may hold one `{{` only.** A secret value
  holding `{{` would stop Authelia starting. `secret.py set` refuses a `{{` in any value the
  cluster reads, naming the key and never the value. Log level `trace` writes each filtered
  config, the key included, to the log as base64. ENFORCED:
  `tests/services/authelia/test_authelia_config_schema.py`.
- **The `local.` cookie must stay first in `session.cookies`.** Authelia takes the first cookie
  domain that matches the request, so with the public entry first a `.local` login lands on the
  public cookie. Each entry needs its own `name`, or the two sessions overwrite each other.
  `.local` one_factor works only because LAN requests arrive from internal IPs; a login through
  Cloudflare arrives from a public IP and is forced to two_factor.
- **A cookie whose `default_redirection_url` equals its `authelia_url` crash-loops Authelia**,
  which refuses that config at boot.

The pod's crowdsec-agent sidecar restarts its agent inside the container, so verify it by
`up{job="crowdsec-authelia-agent"}`, never by the restart count.

## A 431 behind SSO is Authelia's read buffer, and `authelia_session*` is a cookie name, not a secret

- **`authelia_session*` is a cookie name, not a secret name.** The session secret is
  `authelia_secret`, tracked in `secrets/secret_rotation.yml` at tier `assisted`; the
  `authelia_session*` strings are cookie names
  (`k8s/roles/authelia/defaults/main.yml:authelia_k8s_cookie_name`), so the registry holds
  no such key and that absence is not an untracked credential.
- **A 431 with Traefik's `OriginStatus: 0` behind SSO is Authelia's read buffer**, not the
  backend. forwardAuth sends Authelia the full URI and cookies, and fasthttp rejects a request
  larger than `server.buffers.read` (16384 in `templates/config/configuration.yml.j2`). The Pi-hole
  query log's long URLs hit it. Raise the buffer rather than chase the backend.

## The portal is `auth_exempt`, routes name the `authelia` chain, and the claim is on the daily R2 tier

- **`auth_exempt` on its own entry**, since it is the middleware every other route calls.
  Gating the login portal behind a login would be a redirect loop. The route is built by
  `scripts/renderer/builders/edge.py:default_ingressroutes`, so `rate-limit` still applies.
- **Traefik removes the sign-in cookies from every request it passes to an app, so only the portal
  receives them.** The strip is the last member of the `authelia` chain, because forwardAuth needs
  the cookie, and a route with no forward-auth names `session-strip` itself. The portal's two
  routes must never name it, or no sign-in holds. ENFORCED:
  `tests/k8s/edge/test_route_gates.py::test_every_router_strips_the_sign_in_cookies_after_the_gate`.
- **`authelia-config` is on the daily R2 tier.** Sessions live in redis, not on the claim.
- **A failed `snapshot-authelia-<digest8>` Job holds every deploy, and sign-in keeps running.** The
  Job snapshots `authelia-config` before each change to this role, so the running pod is untouched
  when it fails. To clear it, the operator fixes what the Job's log names, runs `sudo k3s kubectl -n
  flux-system delete job <the failed Job>` and `gh variable set DEPLOY_HOLD --body none -R
  DanielH2018/server`, and dispatches `promote`. A volume at its snapshot limit takes Branch 3 of
  `docs/recovery/drills/volume-snapshot-drills.md` instead.
- **Routes name the `authelia` Middleware, which is a chain, not the forwardAuth.** Its first member
  clears X-Forwarded-Host/-Uri/-Method so forwardAuth rebuilds them, and no route names
  `authelia-forwardauth` directly; the same unit is copied into the observability namespace. ENFORCED: `tests/k8s/edge/test_forwardauth_rebuilds_request_target.py`.

## A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render

A service's policy is the `auth_tier: one_factor | two_factor` on its gated entry in
`k8s/services.yml`, not a rule in this role. `templates/config/configuration.yml.j2` renders
one rule per tier from those entries through `template_filters/authelia_access.py`, plus a `deny`
that keeps `claude-ui` on LAN names, the rules for Claude's accounts, Karma's
pair and two wildcards. A generated rule names only the LAN name, so
the public name keeps the `*.<domain>` wildcard's `two_factor` whatever the entry declares.

**Claude's three accounts change nothing on a `.local` name.** One rule at the end of theirs
refuses every POST, PUT, PATCH and DELETE on `*.local.<domain>`. An app that reads with POST
names those paths in `post_reads`. The rule cannot reach the login portal, whose route carries
no Authelia middleware.

**An entry's `claude_access` says which of the accounts read the app.** `closed` admits none,
`tests_only` admits `claude-ui`, and `operator_sessions` admits `claude-ui` and `claude-agent`.
`read_only` admits `claude-unix` too, and an entry without the key is `read_only`. An app that
writes over a WebSocket takes `closed`, because Authelia matches the upgrade as a GET, so decide
the key when you add a service with no login of its own. ENFORCED:
`tests/services/authelia/test_authelia_access_tiers.py::test_claudes_accounts_reach_what_the_entry_declares`.

**`karma.local.<domain>` and `karma.<domain>` take a pair of `subject:`-scoped rules.** Karma can silence a
page, so each host takes `two_factor` for `group:admins`, and a `deny` rule for the same domain
follows it. Authelia skips a rule whose subject does not match, so without the `deny` a user
outside `admins` would fall through to a wildcard: `*.local` at `one_factor`, or `*.<domain>` at
`two_factor`. ENFORCED:
`tests/services/authelia/test_authelia_access_tiers.py::test_a_user_outside_admins_is_denied_a_silence_ui`
and `tests/services/authelia/test_authelia_access_tiers.py::test_the_public_silence_ui_admits_admins_only_from_any_source`.

**A gated entry without `auth_tier` fails the render** — in
`validate/render_lib/k8s.py`, in the test render and in a real deploy alike — so a new service cannot ride
the wildcard by omission. ENFORCED:
`tests/services/authelia/test_authelia_access_tiers.py`.

## OIDC clients: Grafana stays `one_factor` on the LAN, and `vault-mcp` is a public client

The relying parties are in `templates/config/configuration.yml.j2`:
`grafana`, `headlamp`, `qui` and `vault-mcp`. The `qui` client's policy admits the
operator alone (`k8s/roles/qui/CLAUDE.md`). **Headlamp takes the
`lan_one_factor` policy**: `one_factor` from RFC1918 and `two_factor` elsewhere, as its route does.
Grafana's `grafana` policy is the same, and refuses `claude-unix` first, as its route does.
Grafana must stay `one_factor` on the LAN, because `two_factor` stalls the headless `-m ui` browser
on a TOTP prompt no test can answer. **Headlamp's relying party is the KUBERNETES API SERVER**, not the app, so its
`claims_policy` serves the API server's mappings in `hosts/components/k3s-server/templates/authentication-config.yaml.j2` and both of this portal's
issuers must be trusted there. Each confidential client's secret is stored hashed, so one that
needs the plaintext too takes two SOPS keys that rotate together.

**`vault-mcp` is the claude.ai custom connector, and its relying party is the vault-mcp
server.** The server accepts only an RS256 access token whose `aud` holds
`k8s/vars.yml:vault_mcp_connector_url`, the client's only `audience`. Its `vault_mcp`
authorization policy admits the operator alone, at `two_factor`, and every sign-in shows the
consent page (`consent_mode: 'explicit'`).
`tests/services/authelia/test_authelia_vault_mcp_client.py` holds the public client type, the
policy, PKCE, grant types, consent, the consent page's client name and the 7d lifespan.
`k8s/roles/vault-mcp/tests/test_oauth_resource.py::test_authelia_grants_the_audience_and_issuer_the_rendered_server_requires`
holds the client and the server to the same URL and issuer.

**`vault-mcp` is a public client, with no secret.** The operator ruled so, because
claude.ai's token calls sent a secret that did not match
(`docs/adr/0043-the-vault-is-exposed-through-an-oauth-remote-mcp-server.md`). A connector added
with the secret left blank uses the client ID as a public client.

**Without a secret, consent and 2FA are the only guards against a tricked approval.** Anyone can
add a claude.ai connector with the client ID `vault-mcp`. It shares the one redirect URI, so the
consent page looks the same whoever started the sign-in. The operator must approve only a
sign-in they started themselves, and the client name on the consent page says so. A browser that
holds a live `two_factor` session, which `remember_me: '1M'` keeps for a month, asks for no 2FA,
so there the consent click is the only guard. S256 PKCE protects only a flow the real client
started, because in a flow an attacker starts, the attacker holds the verifier. An approved
attacker-started flow, plus a leak of the callback URL within the code's 1m lifespan, therefore
yields a token at Authelia's public token endpoint. A dynamic-registration proxy would be no
stronger, because it would register any caller too. The vault-mcp server pins the operator's
`sub`, which refuses a token
issued to any other Authelia user. It does not refuse a tricked approval, because that token
carries the operator's own `sub`. The operator ruled out limiting consent
approvals to known networks.

**A connector in use never asks for 2FA again.** The `vault_mcp` lifespan gives a refresh token
7 days, and Authelia 4.39.28's provider (authelia.com/provider/oauth2 v0.3.2) gives each
refreshed token a fresh 7 days from the refresh. The 7 days are therefore an idle limit, not a
login limit, and the provider has no cap on a grant's total age. A connector in use refreshes
hourly, so the limit bounds only an unused or stolen grant. The provider rotates the refresh
token on every refresh, and a reused one revokes its whole grant
(`handler/oauth2/flow_refresh.go:handleRefreshTokenReuse`). A theft therefore shows up as the
connector suddenly needing a fresh sign-in, not as silent access for the whole lifespan.

**Two switches end the connector's access, and only one is permanent.**

- `authelia_k8s_vault_mcp_client: false` suspends every grant once it lands. The OAuth2 sessions
  stay in Authelia's storage, so they work again when the switch is turned back on. Leaving it
  off past the 7d idle lifespan also revokes them.
- Rotating `authelia_oidc_hmac_secret` (`docs/deploy/secret-rotation.md`) revokes permanently: every
  refresh token stops verifying. It costs little, because grafana and headlamp hold no refresh
  token: each lists only the `authorization_code` grant, and neither requests `offline_access`.

Either way, an access token already issued stays valid for up to its 1h lifespan, because the
vault-mcp server checks the RS256 token offline and does not introspect.

The signing key has a Secret of its own, `authelia-oidc-jwk`, which `builder.py` writes as
`oidc-jwk-secret.yaml`, because Flux strips the newlines from a placeholder's value. The role
lists that file in `render_sops_manifests`, so a placeholder render leaves it out. The Deployment mounts it at `/oidc-jwk`, and `jwks[].key` reads it with a
`secret` expression under Authelia's `template` config filter, which `X_AUTHELIA_CONFIG_FILTERS`
turns on.

## Sessions live in redis; verify by surviving a restart, not by a health gate

`session.redis` in `templates/config/configuration.yml.j2` points at the `authelia-redis` Deployment this
role also deploys. Without it the provider is in-memory and every roll of the portal destroys every
session, remember-me included.

- **`authelia-redis` restarts on its own Secret only.** The restart checksum the renderer stamps
  on it hashes the `authelia-redis` Secret, which is all its pod reads. Its pod must name none
  of the portal's ConfigMaps or
  Secrets, or a portal config change would roll the session store and stop sign-in while the new
  pod starts.
  `tests/services/authelia/test_authelia_redis_sessions.py` pins that, the provider block, the
  `wait-for-redis` gate and the 6379 agreement.
- **The store keeps sessions on `authelia-redis-data`, a claim in no backup.** A node reboot, an
  image bump or a redis roll keeps everyone signed in. Redis saves each minute that had a write,
  and `stop-writes-on-bgsave-error no` keeps a full volume from refusing a sign-in. The
  `check-dump` init container renames a dump redis cannot load. A volume that does not attach
  stops sign-in until it does, or until the rollback lever lands.
- **Rotating `authelia_redis_password` or editing redis.conf rolls redis** through its
  restart checksum. To sign everyone out, rotate `authelia_secret`, because a redis restart does
  not. **The rollback lever** is `authelia_k8s_redis_sessions: false` plus a redeploy.
- **Verify by surviving a restart, not by a health gate.** `probe.py health authelia` reads green on
  the in-memory version: log in with remember-me ticked, roll the Deployment, reload a route.

## The `claude-ui` user: rotate a password and its digest together, because a bad digest locks every user out

The users database holds the operator, `claude-ui`, `claude-agent` and `claude-unix`. `claude-ui` is
the identity the headless UI tier logs in as to reach the `two_factor` services without a code off
a phone. The other two are logins for the homelab-ui MCP server, with no groups and no TOTP:
`claude-agent` for a session that runs as the operator, and `claude-unix` for one that runs as the
UNIX user `claude`. daniel-box's host package writes the `claude-unix` password into a file for that
user, so its rotation also needs the next package version there.
The comment above `authelia_k8s_claude_user` in `defaults/main.yml` and the `DECIDED: no groups`
comment in `templates/config/users_database.yml.j2` have the reasoning. The TOTP registration
lives in Authelia's SQLite database rather than the rendered `users_database.yml`. The
`seed-claude-totp` init container re-seeds it from the fixed `authelia_claude_totp_secret` on every
pod start, and fails open so a seed failure never takes SSO down; the `DECIDED:` marker sits at
the container in `builder.py`. ENFORCED:
`tests/services/authelia/test_authelia_claude_ui_user.py`.

- **Rotating a password means minting its digest too.** The template reads each user's digest
  from SOPS, `authelia_password_argon2` and its three siblings, never the plaintext. So
  `secret.py set authelia_password` plus an ordinary deploy changes nothing while the recap reads
  green. The operator-only procedure is *Authelia user passwords* in `docs/deploy/secret-rotation.md`.
- **`secret.py set` refuses a malformed digest before it reaches the cluster.** It requires each
  of the four `_argon2` keys to be the hashing block's argon2id PHC form. A bad digest locks
  every user out of SSO. The refusal names the key and never the value. `set` reads one secret
  at a time, so it does not catch two users holding one digest. ENFORCED, with the `{{` refusal:
  `scripts/secrets_mgmt/tests/test_secret.py::test_set_refuses_what_cannot_be_written_and_leaves_no_file`.
  A digest checks only when the placeholder render places it, which
  `tests/services/authelia/test_authelia_claude_ui_user.py` holds for all five keys.
- A rotation lands without `--tags`, as step 4 of *Authelia user passwords* in
  `docs/deploy/secret-rotation.md` describes.
- **The hashing block must render the nested form with `variant: argon2id`** — the legacy flat form
  multiplied `memory` by 1024 and passed validation silently. ENFORCED:
  `tests/services/authelia/test_authelia_config_schema.py`.
- **Revoking Claude's two_factor reach** is deleting the `claude-ui` block from
  `templates/config/users_database.yml.j2` and redeploying. The rules that name it only narrow it.
