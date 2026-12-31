# Authelia Sessions and Second Factors

Authelia is the sign-in page in front of most services. It offers two optional second factors and
keeps sign-in sessions in its own redis, so a restart of the portal does not sign anyone out.

`k8s/roles/authelia/CLAUDE.md` holds the rules for editing the role.

## Second factors

TOTP and WebAuthn (a security key or passkey) are both available. An `access_control` rule asks for
`bypass`, `one_factor` or `two_factor`, and a `two_factor` rule accepts either second factor.

To enrol, open the portal's security settings in a browser with your authenticator. This is an
operator task.

**A key works only on the portal where you enrolled it.** `auth.local.<domain>` and `auth.<domain>`
share no domain that WebAuthn accepts for both. To use a key on both, enrol it twice.

`templates/config/configuration.yml.j2` holds the WebAuthn settings:

- `display_name` names the portal in the browser's prompt.
- `selection_criteria.attachment: ''` allows a phone, Touch ID or Windows Hello. Authelia's default
  asks for a dedicated key.
- `enable_passkey_login` stays `false`. Turning it on allows sign-in with no password, which changes
  what `one_factor` means for every rule.

**Do not copy a `webauthn` key from the docs site.** Authelia refuses to start on a key it does not
know, and `scripts/validate/render_lib/k8s.py` only checks that the YAML parses. Take a key from the
pinned version's `config.template.yml`,
`https://raw.githubusercontent.com/authelia/authelia/v<tag>/config.template.yml`. Then add it to
`WRITTEN_WEBAUTHN_KEYS` in `tests/k8s/rendered_properties/_config_property_rows.py`, or the
`authelia-webauthn-is-a-checked-second-factor` row fails.

## Sessions live in redis

`session.redis` in `templates/config/configuration.yml.j2` points at the `authelia-redis` Deployment.
Without it Authelia keeps sessions in memory, and every restart of the portal signs everyone out.
`remember_me: '1M'` sets how long the cookie lasts, not where the session is stored.

The sessions sit on the `authelia-redis-data` claim, which has no backup
(`longhorn-nobackup`). They survive a node reboot and a redis upgrade. A lost volume costs one new
sign-in.

- **Redis saves once a minute when something changed, and again when it stops.** A crash or power
  cut loses about the last minute of sign-ins.
- **A full or read-only volume does not refuse a sign-in.** A restart then loads the last save that
  worked.
- **A damaged save file starts an empty store.** The `check-dump` init container renames it to
  `dump.rdb.damaged`.
- **A volume that does not attach stops sign-in** until it attaches, or until you turn redis off.

### Restart and rotation

- A change to the portal's config restarts the portal, not redis.
- Rotating `authelia_redis_password` restarts redis. Sessions survive, and sign-in is unavailable
  until the new pod is up.
- **To sign everyone out, rotate `authelia_secret`**, which encrypts the stored sessions.

### Turn redis off

Set `authelia_k8s_redis_sessions: false` and deploy. Authelia keeps sessions in memory again. Flux
deletes the redis Deployment, Service, NetworkPolicy and Secret, and keeps the claim. The commit
needs these lines, or CI and `promote` refuse it
([Removing an object on purpose](../deploy/flux-deploy-plane.md#removing-an-object-on-purpose)):

```text
Removes-Object: Deployment/homelab/authelia-redis
Removes-Object: Service/homelab/authelia-redis
Removes-Object: NetworkPolicy/homelab/authelia-redis
Removes-Object: Secret/homelab/authelia-redis
```

Turning it off signs everyone out once. Turning it back on signs out whoever signed in while it was
off.

### If the portal waits for redis

The `wait-for-redis` init container runs last and pings redis up to 60 times, 2 seconds apart. Each
try gives up after 2 seconds, so the wait lasts about 2 minutes against a refused connection and
about 6 minutes when packets are dropped. It exists because Authelia gives up on redis after about
9.5 s at start, and a new pod's packets to redis are dropped until the network policy catches up.
An `i/o timeout` in the portal's log points at this.
`tests/services/authelia/test_authelia_redis_sessions.py` pins it.

### Verify by surviving a restart

A health probe and an Authelia 302 both pass even when sessions are in memory. Sign in with
"remember me" ticked, run
`sudo k3s kubectl -n homelab rollout restart deploy/authelia --field-manager=homelab-operator`
(**operator-only**), wait for Ready, then reload a protected page. You pass if you are still signed in. After a change to the network policy,
also recreate the redis pod and read the portal's restart count.

## Traps

### The one-time code arrives by email, and the startup check is off on purpose

Authelia sends identity-verification codes, such as for registering a second factor, to the operator's inbox
through Gmail. It sends from `smtp_notify_address`, a Gmail account that only sends, and signs in
with `smtp_notify_app_password`. Alertmanager and monitor-bridge use the same login. A code expires
after about 5 minutes. If it goes stale, resend it in the browser.

**`disable_startup_check: true` is deliberate, and it belongs under `notifier`, not under
`notifier.smtp`.** With the check on, a Gmail outage at start stops the portal and so most services.
monitor-bridge's `email_backstop` tests the password instead, and `DiscordDeliveryFailing` pages a
failure. `tests/services/alertmanager/test_smtp_wiring.py` holds the nesting, because one level
deeper renders and lints clean and then fails to start.

**No check boots a notifier change before production.**
`tests/services/authelia/test_authelia_config_schema.py` checks the `notifier` values against the
pinned release's schema. Because the startup check is off, a placeholder password is enough to prove
that the config parses and the pod starts.

If mail is down, set `authelia_k8s_smtp_notifier: false`. Authelia then writes the code to
`/config/notification.txt` in the pod. Reading it needs `sudo k3s kubectl` on daniel-box.

### `authelia_session*` is a cookie name, not a secret name

The session secret is **`authelia_secret`**. Each `authelia_session*` string is a cookie name, set by
`k8s/roles/authelia/defaults/main.yml:authelia_k8s_cookie_name`. So the rotation list has no
`authelia_session` entry, and nothing is untracked.

`authelia_secret` is in `secrets/secret_rotation.yml` at tier `assisted`. Rotating it signs everyone
out and loses no data. The date there can be older than the last change, so read
`secret_rotation.py audit` before calling the key stale.

## The `claude-ui` user

The users database holds the operator, `claude-agent`, `claude-unix` and `claude-ui`. The headless UI checks sign in
as `claude-ui` to reach the `two_factor` services (code-server, n8n, longhorn) without a code from a
phone. `scripts/diagnostics/ui_login.py` does that, and
`k8s/roles/authelia/defaults/main.yml:authelia_k8s_claude_user` holds the reasoning.

The `seed-claude-totp` init container registers its TOTP secret, `authelia_claude_totp_secret`, in
Authelia's database at every pod start. A failed seed lets the portal start anyway: the error is in
the container's log, and the UI checks' `two_factor` sign-in fails. After you rotate that secret,
the portal restarts and re-seeds by itself.

**Changing a password means minting its digest too.** Authelia reads only the digest, such as
`authelia_password_argon2`. So `secret.py set authelia_password` and a deploy change nothing, and the
old password still works. The operator-only steps are in
[Authelia user passwords](../deploy/secret-rotation.md#authelia-user-passwords-mint-the-digest-then-store-both).

**The hashing settings appear twice, and neither one verifies an existing password.** Authelia reads
the algorithm from the stored digest. `authentication_backend.file.password` in
`templates/config/configuration.yml.j2` applies only to digests Authelia creates, and the rotation
steps pass their own flags. The two must stay equal, and no test compares them.

**Keep that block in the nested form, with `variant: argon2id`.** The old flat form reads `memory` in
a unit 1024 times larger, passes validation, and no sign-in shows it.

To remove Claude's `two_factor` access, delete the `claude-ui` block from
`templates/config/users_database.yml.j2` and deploy. The access rules that name the user only narrow
it, so they can stay.

## Why it works this way

- **2026-09-09.** Codes moved from a file in the pod to email, so a password reset needs no operator
  at a terminal.
- **2026-09-10.** Three restarts in one day each signed everyone out. Sessions moved to redis.
- **2026-09-10.** The first redis deploy left sign-in down for about seven minutes, because the new
  pod's packets were dropped until the network policy applied. `wait-for-redis` followed.
