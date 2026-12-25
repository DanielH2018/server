# Authelia sessions, second factors and the SSO traps

Working-out moved off `k8s/roles/authelia/CLAUDE.md` (#2997), which a session reads on
every touch of the SSO gate. The role doc keeps the access-control rule, the OIDC client list and
the traps a session must not break; this page keeps the second-factor account, the redis session
incident and its init-container gate, the identity-verification notifier's history, the
cookie-name-versus-secret-name rule and the `claude-ui` user. How the pod's CrowdSec sidecar
starts is in `docs/edge/crowdsec-waf-record.md`.

## Second factors

TOTP and WebAuthn, both optional, neither required by any `access_control` rule — the policies
are `bypass` / `one_factor` / `two_factor`, and a `two_factor` rule accepts either factor.

**WebAuthn was never off.** Authelia's `webauthn.disable` defaults to false, so this portal has
offered a security key or passkey since it was built; what #1502 actually changed is that the
knobs are now pinned in `templates/config/configuration.yml.j2` instead of inherited. `display_name`
names this portal in the browser prompt, `selection_criteria.attachment: ''` is the one
non-default value (Authelia's default `cross-platform` asks for a dedicated key and excludes a
phone, Touch ID or Windows Hello), and `enable_passkey_login` stays **false** — that is
first-factor passwordless login, which would change what `one_factor` means for every rule
rather than adding a second-factor choice.

**A credential is bound to the origin it was registered at.** An RP ID must be a registrable
suffix of the origin, and `auth.local.<domain>` and `auth.<domain>` share none that covers
both — so a key enrolled on the LAN portal does not work on the public one. A user who wants
both enrols twice. This is a WebAuthn spec constraint, not a setting to fix.

**Do not add a `webauthn` key from the docs site.** Authelia refuses to start on a key it does
not recognise, this pod rolls under `Recreate` in front of most public routes, and
`validate/render_lib/k8s.py` only asks whether the YAML parses. The pinned version's own
`config.template.yml` is the source —
`https://raw.githubusercontent.com/authelia/authelia/v<tag>/config.template.yml` — and
the `authelia-webauthn-is-a-checked-second-factor` row in
`tests/k8s/rendered_properties/_config_property_rows.py` holds the rendered block to the keys someone
checked against that source — deliberately narrower than what 4.39.21 accepted when the keys were checked on 2026-09-29, so adding a key
means editing `WRITTEN_WEBAUTHN_KEYS` there as well, which is where the check belongs.

Enrolment is a browser action at the portal's security settings and needs a physical
authenticator, so it stays an operator task; the headless UI tier is unaffected, because
`ui_login.py` posts to the first-factor API and drives TOTP as `claude-ui` rather than touching
the portal's login page.

## Sessions live in redis

`session.redis` in `templates/config/configuration.yml.j2` points at the `authelia-redis` Deployment
this role also deploys. Without that block Authelia's provider is **in-memory** — the 4.39.21
`config.template.yml` read on 2026-09-29 says "Memory is the provider unless redis is defined" — so every roll of
the portal destroyed every session, including remember-me ones. `remember_me: '1M'` sets the
cookie's lifetime and overrides the inactivity timer; it does not change where the session is
stored. Three rolls in one day on 2026-09-10 is what surfaced it.

**A roll is cheap here, which is why this matters.** The portal rolls whenever its config
changes, and with several worktrees editing this role at once that is several times a day.
`authelia-redis` restarts on its own Secret only: its pod reads nothing but the `authelia-redis` Secret, so its
`checksum/restart` never moves with the portal's config.
`tests/services/authelia/test_authelia_redis_sessions.py` pins that, the redis provider block,
and the 6379 agreement between the containerPort, the Service and the NetworkPolicy.

**`authelia_secret` is load-bearing now.** The pinned template says it "is only used with Redis
/ Redis Sentinel," so until the redis block existed it encrypted nothing.

**The store keeps sessions on a claim in no backup.** `authelia-redis-data` is on
`longhorn-nobackup`, so sessions survive a node reboot, an eviction and a Renovate bump of
`authelia_k8s_redis_image`. Sessions are a cache with a one-month ceiling, so a lost volume
costs one new sign-in and no restore.

- **Redis saves a snapshot each minute that had a write, and a last one on SIGTERM.** A crash or a
  power cut loses at most about the last minute of sessions. A sign-in made in that minute has to
  be repeated.
- **A full or read-only volume does not refuse a sign-in.** `stop-writes-on-bgsave-error no`
  keeps redis accepting writes after a failed save, and `shutdown-on-sigterm force` lets it exit
  when the last save fails. A restart then loads the last save that succeeded.
- **A damaged dump starts an empty store.** Redis exits on a dump it cannot load, so the
  `check-dump` init container runs `redis-check-rdb` first and renames a rejected file to
  `dump.rdb.damaged`.
- **A volume that does not attach stops sign-in** until it attaches, or until the rollback lever
  below lands.

**Rotating `authelia_redis_password` rolls redis.** The password and redis.conf live in the
`authelia-redis` Secret, so a change to either moves redis's `checksum/restart` and Flux rolls
it (#7575). Redis reads both only at start. The stored sessions survive the roll, and sign-in is
unavailable until the new pod is up. **To sign everyone out, rotate `authelia_secret`**, which
encrypts the stored sessions; a redis restart no longer does it.

**The rollback lever is `authelia_k8s_redis_sessions: false` plus a redeploy.** Authelia goes
back to memory sessions. Flux deletes the redis Deployment, Service, NetworkPolicy and Secret,
and keeps only the claim, which carries `prune: disabled`. The commit that flips the lever needs
these lines, or CI and `promote` refuse it
([Removing an object on purpose](../deploy/flux-deploy-plane.md#removing-an-object-on-purpose)):

```text
Removes-Object: Deployment/homelab/authelia-redis
Removes-Object: Service/homelab/authelia-redis
Removes-Object: NetworkPolicy/homelab/authelia-redis
Removes-Object: Secret/homelab/authelia-redis
```

Turning it off signs everyone out once. Turning it back on signs out whoever signed in while it
was off.

**An unreachable redis at boot used to crashloop the portal, and the `wait-for-redis` init
container is what stops it.** If redis is unreachable at boot Authelia retries the session
backend 19 times at 500ms and then exits (`internal/session/provider.go`, `StartupCheck`) —
about 9.5s of tolerance. Deploying #1599 outran it: the portal restarted 7 times, blew the 300s
rollout wait twice, and SSO was down for about seven minutes.

**The cause is kube-router's source-pod lookup lagging pod creation, not an image pull.** This
paragraph and the comment beside the redis block in `templates/config/configuration.yml.j2` both said
image pull until #1626, and drew the wrong conclusion from it — that the race bites a first
deploy and never a restart, so it was an acceptable cost. The pod's log named an `i/o timeout`
rather than `connection refused`, and redis came up 1/1 on its first try and has never
restarted, so the packets were dropped by `networkpolicy-authelia-redis` not yet being
programmed for the new pod. A policy-programming race recurs on any recreation of the redis pod
— an eviction, a node reboot, a Renovate bump of `authelia_k8s_redis_image` — and under
`Recreate` each occurrence takes SSO down for the fleet, including the tools to fix it.

`wait-for-redis` converts that crashloop into a wait: 60 × 2s of `redis-cli -h authelia-redis
ping`, gated on `PONG` in the output rather than on redis-cli's exit code, which is 0 on a
NOAUTH reply. It runs **last**, after `crowdsec-config-install`, which writes local volumes and
needs no network, so its work overlaps the policy lag. It uses `redis-cli` rather than the busybox
`nc -z` the sibling gates in `crowdsec` and `n8n` use: that precedent rests on their own image
being busybox-based, and under `Recreate` an init container failing on a missing applet is an
SSO outage rather than a retry. `tests/services/authelia/test_authelia_redis_sessions.py` pins
the gate.

**Neither the deploy's gates nor the repo tests could see the original failure.** The manifests
render and apply cleanly, `probe.py health authelia` reads green once it settles, and the
rollout failure surfaces as a timeout naming `rollout status` rather than the policy. Verify
this one by recreating the redis pod and reading the authelia pod's restart count.

**Verify by surviving a restart, not by a health gate.** `probe.py health authelia` and an
Authelia 302 both read green on the in-memory version — the redirect fires in the forward-auth
middleware before the backend is reached. Log in with remember-me ticked, `kubectl -n homelab
rollout restart deploy/authelia`, wait for Ready, then reload a protected route. Still
authenticated is the pass.

## Traps

### The one-time code arrives by email, and the startup check is off on purpose
Authelia used the **file** notifier until 2026-09-09, which put identity-verification codes in
`/config/notification.txt` inside the pod and made every password reset an operator task. It
now uses the SMTP notifier against Gmail on `submissions://smtp.gmail.com:465`, authenticating
with `smtp_notify_app_password` — the same app password Alertmanager's `email` receiver and
monitor-bridge use.
Codes go to the operator's inbox; nothing needs `exec`.

**`disable_startup_check: true` is deliberate, and it belongs to `notifier`, not to
`notifier.smtp`.** Authelia probes the SMTP server at boot and refuses to start when the probe
fails. This portal is the forward-auth gate in front of most public routes and rolls under
`Recreate`, so a Gmail blip would take SSO down for the fleet — including the tools to fix
it — to protect a mail nobody is waiting on. The credential is not unwatched: monitor-bridge's
`email_backstop` re-authenticates it on a throttle, and `DiscordDeliveryFailing` pages a
failure. The `DECIDED:` marker sits at the line; `tests/services/alertmanager/test_smtp_wiring.py` holds the
nesting, because one level deeper is valid YAML that renders and lints clean and then fails to
boot.

Codes still expire in ~5 min, the Authelia elevated-session default. Resend in the browser if
one goes stale.

**A schema check covers the parse; nothing covers the boot.**
`tests/services/authelia/test_authelia_config_schema.py` validates the rendered `notifier` block's
values against the vendored schema for the pinned release (#2945). It rejects a wrong address scheme,
a quoted `true` or a malformed timeout. No check covers the pod starting on the config, so a notifier
change reaches production as its first boot. With the startup check off, Authelia opens no SMTP
connection at boot, so a literal stand-in credential proves the config parses and the pod comes up.

**HISTORY — a staging guest rehearsed notifier changes on such a stand-in credential until it was retired on 2026-09-29 (#2941).**

If mail is down and you need the break-glass path, the file notifier is one edit away in
`templates/config/configuration.yml.j2`; reading it back needs `sudo k3s kubectl` on **daniel-box**
(the readonly SA cannot `exec`, and k3s does not run on daniel-server).

### `authelia_session*` is a cookie name, not a secret name

The session secret is **`authelia_secret`**. That one SOPS key fills `session.secret` on both
portals — the retired Docker one (the `configuration.yml` template, deleted in #2385:
`git show 2460d0675fd748e70fcbcde87185371ffd62402b:ansible/roles/containers/archive/authelia/templates/`) and this one (the `session:` block of
`k8s/roles/authelia/templates/config/configuration.yml.j2`). Every `authelia_session*`
string in the tree is a **cookie** name instead: `authelia_session` on the Docker portal,
`authelia_session_k8s` here (`k8s/roles/authelia/defaults/main.yml:authelia_k8s_cookie_name`).
Searching the rotation registry for `authelia_session*` therefore
finds nothing, which reads as an untracked credential.

The rotation state of `authelia_secret` is settled:

- `authelia_secret` is in `secrets/secret_rotation.yml` at tier `assisted`, and
  `secret_rotation.py audit` reads it `ok`. `sync` adds nothing.
- The tier is right. Rotating this key re-signs session cookies, so every user is logged out
  and no data is lost. It needs none of the `pinned` care `authelia_storage` takes
  (`docs/deploy/secret-rotation.md`).

**The registry records `last_rotated: '2025-12-15'` for this key, and that is not drift.**
`audit` advances the date in memory to the day git shows the ciphertext last changed, then
writes nothing back — git is the source of truth, which is why `sync` leaves an existing date
alone. Read the audit line before concluding that a registry date means a key is stale.

## The `claude-ui` user

The users database holds the operator, `claude-agent` and `claude-ui` — the identity the headless
UI tier logs in as so it can reach the `two_factor` services (code-server, n8n, longhorn)
without a code typed off a phone. `authelia_k8s_claude_user` in `defaults/main.yml` carries the
reasoning; `scripts/diagnostics/ui_login.py` is the consumer.

Its TOTP registration is **not** in the rendered `users_database.yml`. Authelia keeps
registrations in its SQLite database whatever the authentication backend is. So the
`seed-claude-totp` init container in `builder.py` runs `authelia storage user
totp generate --force` on every pod start, from the `claude-totp-secret` key of the
`authelia-config` Secret, which renders `authelia_claude_totp_secret`. The secret is fixed, so
re-seeding writes an identical row. It runs `authelia storage migrate up` first, because `totp
generate` refuses a schema older than its binary. The seed fails open: a failure logs to the
container's stderr and the portal still starts, so a missing row shows as the UI tier's
`two_factor` login failing rather than as an SSO outage. It replaced a deploy task that exec'd
into the running pod (target slice D5, step 26).

**Rotating a password means minting its digest too.** Each user's argon2 digest is its own SOPS
key, `authelia_password_argon2` and its two siblings, and the role renders those, never the
plaintext. So `secret.py set authelia_password` followed by an ordinary deploy changes nothing: the
recap is green and the portal goes on accepting the old password. The operator-only procedure,
*Authelia user passwords* in `docs/deploy/secret-rotation.md`, mints and validates the new digest and
stores it beside the plaintext.

Rotating `authelia_claude_totp_secret` needs no flag. The changed Secret rolls the portal, and
the init container re-seeds the row on the new pod's start.

**The hashing parameters are configured twice, and only one of them verifies anything.**
`authentication_backend.file.password` in `templates/config/configuration.yml.j2` builds the hasher
Authelia uses to MINT digests — a portal password reset, nothing else. Verification reads the
algorithm off the stored `$argon2id$` PHC prefix instead (`crypt.Decode` in
`internal/authentication/file_user_provider_database.go`, reached from `CheckUserPassword`), so
changing that block cannot break an existing login. The digests in the Secret are minted by the
`authelia crypto hash generate argon2` command in the rotation procedure in
`docs/deploy/secret-rotation.md`, with its own explicit flags, which is the other copy.

**That block renders the canonical nested form, and the legacy flat form is a trap.** It said
`algorithm: argon2id` with `iterations`/`memory`/… as siblings until #1621. `argon2id` is a
recognised alias, but the same code path that aliases it carries the flat parameters across in
legacy units — `config.Argon2.Memory = config.Memory * 1024` — so `memory: 65536` meant 64 GiB
of effective argon2 memory, 1024× the CLI flag that mints the hashes. It passed validation
silently (`MemoryMax` is `math.MaxUint32`) and no login could show it. `variant: argon2id`, not
the short `id`: the parser takes either, the published v4.39 schema's enum takes only the long
spelling, and that schema is what `tests/services/authelia/test_authelia_config_schema.py`
validates the rendered block against.

**Revoking Claude's two_factor reach** is deleting the `claude-ui` block from
`templates/config/users_database.yml.j2` and redeploying. The rules that name the user only
narrow it, so they can stay.
