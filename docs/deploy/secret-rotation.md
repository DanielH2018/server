# Secret rotation — audit, tiers, and runbooks

Each secret has a file of its own under `secrets/values/`. A plaintext registry
(`secrets/secret_rotation.yml`) and the tool `scripts/secrets_mgmt/secret_rotation.py` track their
rotation. A daily server timer (`homelab-secret-rotation-audit.timer`, the `secret-rotation`
component of the `homelab-daniel-box` package) writes the `secret-rotation-audit` textfile verdict.
`SecretRotationAuditFailed` pages when any secret is past its per-tier window, or when a
secret has a file but no registry row. `SecretRotationAuditNotReporting` pages when
no verdict has arrived for 25 hours.

Due dates are **staggered** by a deterministic per-name offset, so the registered secrets
come due a few at a time across the year — never all on one day. The offset lives in the
due-date calculation rather than in `last_rotated`, which is what makes it survive a
rotation: a batch rotated in one commit carries one date, and a batch
that shared its stamp would otherwise share its next due date too. The offset only ever
pulls a due date **earlier** than the tier cadence below, never later. The
[Secrets reference](../reference/secrets.md) lists them, with each one's tier and due date.

## Daily use

```bash
uv run python scripts/secrets_mgmt/secret_rotation.py sync     # after adding, rotating or removing a secret
uv run python scripts/secrets_mgmt/secret_rotation.py audit    # what's due / overdue, by tier
```

`sync` edits the (git-tracked) registry — **commit it**. It registers a new secret with
today's date, deletes the row of a secret that has no file, and moves a row forward to the date
git shows the secret's ciphertext last changed. Git shows a rotation only once it is committed, so
run `sync` after that commit. The audit and the [Secrets reference](../reference/secrets.md) both read
their dates from the registry alone, and neither writes it.

`audit --check`, which the `secret-rotation-registry-sync` hook runs, fails when a row is more
than 30 days older than the date git shows
(`scripts/secrets_mgmt/git_dates.py:MERGE_GRACE`). The allowance is there because a squash merge
dates the change to the day it merges. When git cannot date the secrets, as in a shallow clone,
`sync` and `audit --check` exit 1 and `sync` writes nothing. The daily audit reads no git history.

## How a secret is stored

`secrets/values/<name>.sops.env` holds one secret, as one `<name>=<ciphertext>` line of a SOPS
dotenv. `secrets/values/<name>.sops.bin` holds one whole in SOPS's binary format, for a value a
dotenv or a substitution cannot carry, such as a PEM key or an all-digit account number. The
file's name is the secret's name, and the file is its only copy. `scripts/lib/secret_store.py` is
the one reader of both formats.

A file's recipients are the machines that read the secret, daniel-box's operator key and the
off-site recovery key:

- **The cluster.** The bundle ships the files the render names. The `cluster-vars` Kustomization
  decrypts the dotenv files with the cluster's key into the Secret `homelab-cluster-vars`, and
  each substituting Kustomization reads `${<name>}` from it. A role that lists a secret in
  `render_sops_manifests` ships its binary file as one field of a Secret.
- **A host.** Its package ships each file its tree names, and `homelab-secrets` decrypts them
  with that host's own key. A host reads the dotenv format only.

```bash
uv run python scripts/secrets_mgmt/secret.py set <name>      # reads the value from stdin or a hidden prompt
uv run python scripts/secrets_mgmt/secret.py check           # needs no key; prek and CI run it
```

`set` needs no private key, because it only encrypts. It takes the readers and the format from
the tree, so add the reader first. It refuses a value that a reader cannot carry, and names the
key and never the value (`docs/deploy/homelab-render.md`, *The standalone-value guard*). A secret that gains or loses a reader needs its value again, through `set`.

`check` fails when a file holds plaintext or a second value, when its recipients are not exactly
its readers, and when a hand edit left it in the wrong format. It also fails when `secrets/`
holds any other store beside `values/`.

One gap remains. `sync` reads any new ciphertext as a rotation while the recipients stay the
same, so a `set` that repeats the same value resets the secret's date.

## Storing a value from a prompt

Storing a value is **operator-only** unless the value is generated in the same command. A value
typed into the command stays in the shell's history file and shows in the process list, so `set`
prompts for it. Run this from the checkout's root, and paste the value when it waits. Nothing
shows as you paste:

```bash
uv run python scripts/secrets_mgmt/secret.py set <name>
```

A value of several lines, such as a PEM key, comes from its file instead: add `< <file>`. The
command prints the secret's readers when it is done.

## Rotating a value the cluster reads

A value can have several consumers Flux applies, as `peanut_password` does for homepage and
peanut, and a host package can read it too. All of them take the secret's one file, so there is
no copy to refresh.

1. Store the new value (*Storing a value from a prompt*, above) and commit the file.
1. Run `uv run python scripts/secrets_mgmt/secret_rotation.py sync`, commit the registry and open
   the PR.
1. Land the PR with `land.sh`. It waits on the `cluster-vars` Kustomization and on every
   Kustomization that depends on it, and on the package of each host that reads the secret. Every
   pod that reads the secret restarts once, because its restart digest is the file's ciphertext.
   The landing ends `needs-manual-apply` when a copy sits where no deploy reaches it, and names
   that copy (*`assisted`*, below).

`uv run python scripts/secrets_mgmt/secret_rotation.py consumers <name>` lists the readers.

## Renaming a secret (not a rotation, but the audit cannot tell)

SOPS binds each value's ciphertext to its key path, so a file cannot simply be moved to the new
name. Rename in one commit:

1. Rename every consumer of the variable. The render fails on a name no secret has, so it finds a
   half-done rename.
1. Store the value under the new name (*Storing a value from a prompt*, above), and delete the
   old name's file.
1. Run `uv run python scripts/secrets_mgmt/secret_rotation.py rename <old> <new>`, which moves the
   registry row to the new name with its date and tier. Run it before `sync`, which deletes a row
   whose secret has no file.

A new file is no rotation evidence, so git's dates do not reset the secret's clock. Prove it with
`secret_rotation.py audit --check` (registry drift) and `audit` (the date held).

## Retiring a secret

To drop a secret that nothing reads any more, delete its file and run
`uv run python scripts/secrets_mgmt/secret_rotation.py sync`, which deletes its registry row and
prints it as `- <name>`. Commit both together. The `secret-rotation-registry-sync` pre-commit hook
(`audit --check`) refuses a commit with a stale row, and the render refuses a name a consumer
still reads.

## Changing the keys every file is encrypted to

daniel-box's key and the recovery key open every file, so replacing either re-encrypts them all.
`sops rotate` mints a new data key, so every ciphertext changes while every value stays the same.
The restart digests hash the ciphertext, so Flux then restarts every workload that reads a secret
and re-runs every verify Job. #7905 dropped one age recipient this way and restarted about 60
services at once. Schedule such a change, and land it alone while the hosts are idle.

The operator chose this cost over a keyed hash of the plaintext (#8061). The `# DECIDED:` marker
at `scripts/lib/secret_store.py:digests` records it.

`secrets/.sops.yaml` lists each machine's public key once, and `check` compares every file with
it. To change a key, edit the list and re-encrypt the files in one PR. Every step is
**operator-only**, and each command runs from `secrets/`:

- **To add a key** to a file, run `sops rotate -i --add-age <key> values/<name>.sops.env`.
- **To remove a key**, run `sops rotate -i --rm-age <key>` on every file that
  `grep -rl <key> values` lists. `sops updatekeys` is not enough: it keeps the file's old data
  key, which every past revision in git also wraps to the removed key. Past revisions stay
  readable with the removed key, so destroy its private half as well.
- **To replace a key**, pass both flags. While both are valid, list both on the machine's line,
  separated by a comma.

### Rotating the cluster key

The cluster keypair decrypts only the secrets the cluster reads. It is the one key in this setup
that `secrets/values/` does not hold. Each step is **operator-only**, and the order keeps a working
key in the Secret `flux-system/sops-age` throughout.

1. Generate a replacement keypair with `age-keygen`, and store its private half in the
   password manager. Add it to `sops-age` as a second entry, `age-next.agekey`.
   Flux's `kustomize-controller` imports every entry in that Secret, so either key decrypts.
2. On a branch, replace the old public key with the replacement's in `secrets/.sops.yaml`, then
   in every file it opens. Run both commands from `secrets/`:

   ```bash
   sed -i 's/<old key>/<new key>/' .sops.yaml
   grep -rl <old key> . | while read -r file; do sops rotate -i --add-age <new key> --rm-age <old key> "$file"; done
   ```

   Every app that reads a secret restarts, because its restart digest is the file's ciphertext.
3. Land the PR with `land.sh`, which waits on `cluster-vars` for a PR that changes a secret the
   cluster reads. Confirm that `flux/cluster-vars` reads `success` on the promoted revision:
   `gh api repos/DanielH2018/server/commits/<sha>/statuses --jq '.[] | select(.context ==
   "flux/cluster-vars") | .state'`.
4. Remove the old entry from `sops-age`, and the old private half from the password manager.

**A suspected compromise needs more than this procedure.** Rotating the key protects future
revisions only. Every past revision in git and every published `sha-<sha>` artifact holds a
copy of each secret the cluster reads, encrypted to the old key. Anyone holding that key can still
read every value in those copies. After a suspected compromise, also rotate every secret the old
key opens, which `grep -l <old key> secrets/values/*` lists before step 2 (**operator-only**). The
key never opens a secret that only the host packages read, so those stay safe.

The registry in `secrets/secret_rotation.yml` does not track the cluster key. The key has no file
under `secrets/values/`, so `registry_drift` would report its row as stale. A lost cluster key
needs no recovery: this procedure replaces it from any host that holds daniel-box's key or the
recovery key. `docs/recovery/break-glass.md` lists the key in its recovery kit.

## Tiers

<!-- Cadences and counts are generated from TIER_DAYS and the registry; edit those. -->
--8<-- "assets/generated/fragments/secret-tiers.md"

- `assisted` — app passwords, API keys and OIDC secrets. An app-side step, below.
- `internal` — app-issued like `assisted`, with no reminder. A secret belongs here only when no
  provider issued it **and** nothing accepts it from the internet without Authelia. When either
  half is in doubt, leave it on `assisted`. The operator chose this on 2026-12-23. Its cost is
  that a value which leaks unnoticed stays valid for longer.
- `external` — provider-managed (Cloudflare, Discord, Mullvad, SMTP, LLM). Mint in the
  provider console.
- `external-90d` — provider-managed like `external`, minted with a 90-day expiry, such as
  the promote workflow's `PROMOTE_TOKEN`. The audit flags the copy before the token expires.
- `pinned` — **must not be naively swapped**. The special procedure, below.
- `ignore` — not a secret: usernames, the R2 bucket name, static addresses. `domain` left
  the store on 2026-10-15 and is a variable in `estate/vars.yml`.

`sync` gives a newly registered key its tier from one name rule in
`scripts/secrets_mgmt/secrets_lib/secret_classify.py`: `*_user` and `*_username` are `ignore`,
and every other key is `assisted`. An `internal`, `external` or `pinned` key gets its tier by an edit
to its `tier` in the registry after that `sync`, and `sync` preserves the edit. No job rotates
a secret unattended. `audit --check` refuses a row whose tier is not in the table above, so a
hand edit cannot register a tier that nothing audits.

### When a secret may be `internal`

A service that takes logins from the internet without Authelia keeps its secrets on `assisted`:
Authelia itself, Home Assistant, Jellyfin, LiveSync, Karakeep and Valheim. `auth_exempt` in
`k8s/services.yml` marks most such services, and a role's builder adds the path-only exceptions.
A change that opens a service this way moves its secrets from `internal` back to `assisted` in
the same PR.

## `assisted` — app-issued (regenerate in the app, then update SOPS)

An `internal` secret is rotated the same way.

General shape: regenerate the credential **in the app**, then take the steps of *Rotating a value
the cluster reads*, above. The landing restarts every consumer in the tree, a host's included.
Examples:
- `*_api_key` (sonarr/radarr/jellyfin/prowlarr): Settings → General → regenerate API key.
  **Bazarr is a consumer of `sonarr_api_key` and `radarr_api_key` that no deploy reaches**, so
  `consumers.OUTSIDE_THE_TREE` lists both, and a landing that rotates either ends
  `needs-manual-apply`. It stores both in its own config on the `bazarr-config` PVC,
  entered through its UI, so there is no template holding them and no redeploy that updates them. After rotating either key,
  set it in Bazarr → Settings → Sonarr → API Key and Settings → Radarr → API Key, then restart
  Bazarr from System → Restart. The restart is required, not cosmetic: Bazarr's SignalR client
  raises `UnAuthorizedHubError` and its thread exits, so it does not retry on a key change alone.
  Missing this on 2026-08-29 left Bazarr reconnecting in a loop that leaked 173 MiB → its 1Gi cap
  in 90 minutes and OOM-killed it; the only visible signal was the "k3s Container OOM" monitor,
  which self-clears one hour after the kill while subtitle fetching stays silently broken.
- **Other apps store copies in their own settings, and no deploy reaches those copies either.**
  `consumers.OUTSIDE_THE_TREE` lists each one below, so a landing that rotates the key ends
  `needs-manual-apply`. The hand step follows each copy.
  - Prowlarr holds `sonarr_api_key`, `radarr_api_key` and `lidarr_api_key` in its application
    entries. After rotating one, set it in Prowlarr → Settings → Apps → that app → API Key.
  - Sonarr, Radarr and Lidarr hold `prowlarr_api_key` in every indexer Prowlarr synced to
    them. After rotating it, run Prowlarr → Settings → Apps → Sync App Indexers. Then check
    that `probe.py arr <app> indexerstatus` reports no failing indexer in each app.
  - Sonarr, Radarr and Lidarr hold `qbittorrent_password` in their download client entry. After
    rotating it, set it in each app under `Settings → Download Clients → qBittorrent →
    Password`.
  - Home Assistant's MQTT integration holds `mqtt_password`, and its NUT integration holds
    `nut_ha_password`. Both are config entries created through its UI. After rotating either,
    set it under Settings → Devices & services → that integration → Reconfigure.
  - Each Obsidian LiveSync client holds `livesync_db_password` and `livesync_sync_token` in the
    plugin's settings on its own device. After rotating either, enter it on every device.
  - InfluxDB holds `scrutiny_influxdb_admin_password` and `scrutiny_influxdb_token` in its own
    database. It reads both from its `INIT_*` env only at first-run setup, and the rotation does
    not roll it. Change the password in InfluxDB with `influx user password`. InfluxDB issues
    the token itself, so create the new one with `influx auth create` before you store it.
  - The CrowdSec LAPI holds `crowdsec_k8s_bouncer_api_key` and `crowdsec_k8s_agent_password`
    in its registrations. The CrowdSec bullet below gives the wait that lets the new
    bouncer key register, and the deletes that let the agents re-register.
  - Each MCP client registered with homelab-mcp holds `homelab_mcp_token` in its own Claude
    configuration. The operator's desktop is one. After rotating it, set the new token on each
    client.
  - n8n holds no copy of a SOPS key: its Google Calendar and Gmail credentials are OAuth2
    grants. A credential added to n8n that copies a SOPS key gets an `OUTSIDE_THE_TREE` row.
- `k3s_readonly_token` (H6.3b): the token of the cluster's read-only ServiceAccount
  (`homelab-readonly` in `kube-system`), which `homelab-k3s-restart` loads to read the API and
  `homelab-k3s-kubeconfig` writes into the read-only `~/.kube/config` on daniel-box and
  daniel-server. It is non-expiring, so rotating it means deleting the ServiceAccount's token
  Secret and reading the
  recreated value with `sudo k3s kubectl -n kube-system get secret homelab-readonly-token -o
  jsonpath='{.data.token}' | base64 -d`, which is **operator-only**. Then store the new value
  with `secret.py set k3s_readonly_token` and commit. `homelab-k3s-restart` reads the credential at its next window. On each node,
  reconcile restarts `homelab-k3s-kubeconfig` when the package lands, because the unit is a
  dependent of the `k3s/readonly-token` output. Plain `kubectl` and the backup-health reader
  get 401 between the deletion and that restart.
- `mqtt_password_hash` and `mqtt_agent_password_hash`: `mosquitto_passwd` writes a
  `username:hash` line. Store only the part after the first `:`, because the builder prepends
  the username itself. `secret.py set` refuses either hash when it holds a colon. The
  claude-code host component renders the plaintext `mqtt_agent_password` into
  `/etc/homelab/mqtt-agent.json` on both hosts, so set it in the same PR as its hash.
- **CrowdSec bouncer keys** (`crowdsec_k8s_bouncer_api_key`, the cluster edge's — the only
  bouncer since E7 retired the Docker edge and its `dockertraefik` key) and the agent password
  (`crowdsec_k8s_agent_password`, shared by all four agents and the `crowdsec-verify` machine).
  Since slice-6 B2 the single LAPI lives in the cluster. Bouncer registration is DECLARATIVE —
  the engine reads `BOUNCER_KEY_*` from its env rather than running `cscli`. Agent
  registration is not: the LAPI pod's `lapi-register` initContainer runs `cscli machines add`
  on every pod start, and adds a machine only when it is absent (#5741). It passes no
  `--force` and has no update path. A deleted machine comes back only when the engine pod next
  starts.
  Flux owns the `crowdsec`, `traefik` and `authelia` roles, and no local script applies them.
  For either value, take the steps of *Rotating a value the cluster reads*, above, up to the open
  PR. Then follow the value's own steps below, and land the PR with `land.sh`, without `--tags`.
  Flux applies all three roles, and the `checksum/restart` annotation the renderer stamps
  rolls each pod that reads the key, the sidecars included (`docs/deploy/flux-deploy-plane.md`, *Restart
  triggers*).

    - **The bouncer key: wait, then land.** At each engine start the image entrypoint registers
      the key under the name `k8straefik`, and only when no row has that exact name. It never
      updates a row that exists.
        1. Once the PR is open, list the rows:
           `sudo k3s kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli bouncers list`.
           While a row is named exactly `k8straefik`, wait. The hourly bouncer prune removes it
           within two hours of an engine start.
        1. Land the PR. The new engine pod registers the new key as `k8straefik`. The serving
           Traefik pod's own row, `k8straefik@<pod IP>`, keeps the old key valid until Traefik
           rolls.
        1. Check that Traefik rolls within 60 minutes of that engine start. After that, the prune
           can remove the new `k8straefik` row, because the new key has never pulled. If the
           roll stalls, restart the CrowdSec pod before Traefik rolls, so that the engine
           registers the new key again.

      **Do not delete the row to save the wait.** `cscli bouncers delete k8straefik` also deletes
      the `k8straefik@<pod IP>` row of the serving Traefik pod, so every route answers 403 until
      Traefik rolls. The one reason to accept that outage is to revoke a leaked old key at once.
      Without the delete, the old key stays valid until the prune removes the old pods' rows,
      within two hours of the Traefik roll. The bouncer-prune section of
      `k8s/roles/crowdsec/CLAUDE.md` has the mechanism.
    - **The agent password: delete the machines, then land.** `lapi-register` never updates a
      machine that exists, so a rotation that skips the deletes leaves every machine on the old
      password. Once the PR is open, run one `cscli machines delete <name>` per machine. There are
      three: `k8s-traefik-agent`, `k8s-authelia-agent` and `crowdsec-verify`. The landing restarts
      the traefik and authelia pods, because the renderer stamps a restart checksum on each
      workload that reads a Secret of its own render. That restart is what rotates them:
      `AGENT_PASSWORD` arrives through a `secretKeyRef`, and env resolves once at pod start, so
      only a new pod reads the new value. Expect the agents to fail their LAPI login from the
      delete until the new engine pod's `lapi-register` runs. The delete comes before the landing,
      so that window spans CI, the merge and Flux's apply. The changed Secret is what rolls the
      engine pod. The agents converge without help: each sidecar restarts its agent inside the
      container until registration lands.

  **What a rejected bouncer key does.** While a row named `k8straefik` holds the old key, the LAPI
  rejects the new one. The bouncer sends its LAPI key to AppSec too,
  because `k8s/roles/traefik/builder_lib/middlewares.py` sets no `crowdsecAppsecKey`.
  AppSec checks that key against the LAPI and answers 401, and the bouncer turns any AppSec
  answer other than 200 or 500 into a 403. The plugin's `bouncer.go` at
  `traefik_k8s_bouncer_plugin_version` has this, and so does CrowdSec's AppSec
  `config.go` at the release the `crowdsec` role's `Dockerfile.j2` pins. A Traefik pod that rolled onto such a key would
  refuse every request, and the roll is `Recreate`, so no old pod would serve meanwhile.
  The `traefik-precheck` Job prevents that (#6095, switched on by #6157). It runs after `crowdsec`
  and before `traefik`, sends the new key to the LAPI, and fails on a 403, so Flux holds
  `traefik` while the old pod serves. Its name changes with the key, so every rotation runs it.
  The `crowdsec-verify` Job cannot prevent it, because it waits on the `traefik` Kustomization
  as well as on `crowdsec` (`flux_verify_after` in the `crowdsec` role's defaults).

  **To recover from a failed `traefik-precheck`** (**operator-only**), start from what `promote`
  has already done. The failed Job fails the promotion. `settle` writes `DEPLOY_HOLD`, then
  resets `prod` to last-good, so the old key is back in the render and the old pod serves.

    1. Confirm both. `gh variable get DEPLOY_HOLD -R DanielH2018/server` names the failed commit,
       and `uv run python scripts/diagnostics/probe.py flux` ends `PROBE-VERDICT: ok`, so
       `traefik` is Ready at the commit `prod` serves.
    1. List the rows as above, and wait until none is named exactly `k8straefik`.
    1. If the failed `traefik-precheck-*` Job still exists after the reset, delete it. Flux never
       re-runs a failed Job under the same name.
    1. Clear the hold, then dispatch the promote workflow for the master tip:

        ```bash
        gh variable set DEPLOY_HOLD --body none -R DanielH2018/server
        gh workflow run promote.yml -R DanielH2018/server --ref master -f sha=<master tip>
        ```

  Verify after: `kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli bouncers list`
  (fresh `last_pull`) and a `kubectl -n homelab logs deploy/traefik` free of LAPI 403s.

- `grafana_admin_password`, `*_password`: change in the app (or its env on first run).
- `google_assistant_service_account`: create a new JSON key for the service account in the
  Google Cloud console, then give the whole downloaded file to `secret.py set` on its stdin. The
  value is multi-line, so it has a Secret of its own, `home-assistant-google-sa`, which
  `k8s/roles/home-assistant/builder.py:google_sa_secret` writes. A rotation changes
  that one small Secret, and Flux applies it once the change lands. Delete the old key in the
  console only after HA has restarted on the new one. `google_assistant_project_id` changes
  only with a new Google project.
- `pi_peer_backup_ssh_key`: generate a new ed25519 keypair, give the private half to
  `secret.py set` on its stdin, and commit the public half over
  `hosts/components/pi-peer-backup-target/pi-peer-backup.pub` and into the `line:` of that
  component's `component.yml`, which `hosts/lib/tests/host_baselines/test_pi_tuning_component.py` and
  `tests/services/pi_peer_backup/test_pi_peer_backup_forced_command.py` hold equal. The private key is
  multi-line, so it has a Secret of its own, `pi-peer-backup-ssh-key`, rendered from
  `k8s/roles/pi-peer-backup/builder.py:ssh_key_secret`, which `promote` applies once the change
  merges. The public half reaches the
  Pi as a new `homelab-daniel-pi` version: the reconcile line arm replaces the line anchored on
  the key comment `pi-peer-backup-cronjob` in the Pi user's `authorized_keys` and never
  removes a line, so the old key is gone as soon as the new version installs. The nightly run
  after the install is the proof.
- The machine keys, the `ubuntu` user's `id_ed25519` on daniel-box and on daniel-server, are
  not in SOPS. To rotate one, generate the new keypair on its node and commit the public half
  as that node's `ssh_machine_key` in `hosts/<node>/vars.yml`. Each host the key logs in to
  pins it with `from=` through a `lines:` entry in its own `package.yml`, anchored on the key
  itself. A new key therefore adds a new line and leaves the old one, which you remove from
  each host's `authorized_keys` by hand once the new version installs.
  `hosts/tests/host_config/test_ssh_machine_keys_pinned.py` names the hosts each key logs in
  to.
- `authelia_oidc_rsa_key_content`: generate a new RSA private key in PEM form, such as with
  `openssl genrsa 4096`, and pipe it into `secret.py set`. The value is multi-line, so it has a
  Secret of its own, `authelia-oidc-jwk`, rendered from
  `k8s/roles/authelia/builder.py`. A rotation changes that one
  small Secret. Authelia reads the key from
  the mounted file through its `template` config filter, so the landing must roll the pod. The
  `checksum/restart` annotation the renderer stamps does, because it hashes the secret's
  ciphertext. The key's `kid` changes with it: each relying party re-fetches the JWKS, and
  tokens signed with the old key stop verifying, so users sign in again. Rotate in an SSO window.
- `authelia_secret` / `authelia_jwt`: rotating forces all users to re-login (not breaking).
- `authelia_oidc_hmac_secret`: Authelia signs its opaque OIDC tokens with it, so a rotation
  invalidates every refresh token, authorization code and opaque access token. Store a new
  random value as *Rotating a value the cluster reads*, above, shows. The only refresh
  tokens are the vault connector's: the `grafana` and `headlamp` clients each list only the
  `authorization_code` grant and request no `offline_access`, so their users at most redo a
  sign-in that was in flight. Jellyfin has no OIDC client.
- To cut claude.ai off from the vault for good, rotate `authelia_oidc_hmac_secret` as above.
  The connector's refresh tokens stop verifying, and it must sign in again with 2FA and
  consent.
- To suspend it, set `k8s/roles/authelia/defaults/main.yml:authelia_k8s_vault_mcp_client` to
  `false`. Its sign-ins and refreshes fail once the PR lands. The OAuth2 sessions stay in
  Authelia's storage, so setting the switch back to `true` revives every grant still inside
  its 7d idle lifespan. Leaving the switch off past that lifespan revokes them too.
- Either way, an access token Authelia already issued stays valid for up to its 1h lifespan,
  because the vault-mcp server checks tokens offline against the JWKS and does not introspect.

### Authelia user passwords — mint the digest, then store both

Each Authelia user has two SOPS keys: the plaintext password and its argon2 digest.
`authelia_password` pairs with `authelia_password_argon2`, and `authelia_claude_password` and
`authelia_agent_password` pair with their `_argon2` keys the same way.
`k8s/roles/authelia/templates/config/configuration.yml.j2` reads only the digests. A changed
plaintext alone therefore changes no login. `secret.py set` refuses a malformed `_argon2` digest
and a `:` in `mqtt_password_hash`, and names the key only. It cannot check that a digest matches
its plaintext. This procedure does.

Each step handles a plaintext password, so the whole procedure is **operator-only**. Run it in a
worktree on a branch, never in the primary checkout. Below, `KEY` stands for the plaintext's
SOPS name.

1. Set the new plaintext with `secret.py set "$KEY"`.
2. Mint and validate the digest in a one-shot pod, because daniel-box has no Docker. The
   plaintext travels over stdin, so it never reaches the pod spec. The flags match the hashing
   block in `configuration.yml.j2`, and
   `tests/services/authelia/test_authelia_argon2_parameters_agree.py` holds the two equal. The
   image is the one `authelia_k8s_image` names in the role's `defaults/main.yml`.

   ```bash
   sops -d --extract "[\"$KEY\"]" "secrets/values/$KEY.sops.env" \
     | sudo k3s kubectl -n homelab run authelia-mint --rm -i --attach --quiet \
         --restart=Never --image="<authelia_k8s_image>" --command -- sh -c '
       IFS= read -r pw
       d=$(authelia crypto hash generate argon2 --password "$pw" --iterations 3 \
             --memory 65536 --parallelism 4 --salt-size 16 --key-size 32 \
           | grep -o "\$argon2id\$[^[:space:]]*")
       authelia crypto hash validate --password "$pw" -- "$d" \
         | grep -qx "The password matches the digest." && printf "%s\n" "$d"' \
     | grep -x '\$argon2id\$v=19\$m=65536,t=3,p=4\$[A-Za-z0-9+/]*\$[A-Za-z0-9+/]*' \
     | uv run python scripts/secrets_mgmt/secret.py set "${KEY}_argon2"
   ```

   A failed validation emits no digest, so `secret.py set` receives an empty value, refuses it
   and changes nothing.
3. Commit the plaintext's file and the digest's file in one commit, then open the PR.
4. Run `land.sh` without `--tags`. Flux owns authelia, and no local script applies it. `land.sh`
   waits on the `cluster-vars` Kustomization, which carries each secret's file, and on every
   Kustomization that depends on it. The renderer stamps a `checksum/restart` annotation
   on the authelia pod, which hashes the ciphertext of each key its Secret references.
   The portal therefore rolls in the revision that carries the new value.
   For a `claude-agent` rotation, the same landing ships both halves: Flux applies the digest,
   and daniel-box's host package installs the plaintext. The two do not apply together. The
   agent's login fails from the moment either half applies until both have. If the authelia
   deploy fails, the host package may already have installed the new plaintext, which the old
   digest refuses. Then fix the deploy or roll back.
5. Log in as the rotated user.

**To roll back a rotation,** revert the rotation commit, which restores both encrypted values
together. The revert is a secrets-only PR too, so land it as in step 4.

**`authelia_claude_totp_secret` follows the same path without the minting step.** Set it with
`secret.py set`, and land as in step 4. The changed `authelia-config`
Secret rolls the portal, and the `seed-claude-totp` init container re-seeds claude-ui's TOTP row
on the new pod's start. Then run `uv run pytest -m ui -k two_factor`; a code derived from the
new secret has to pass. The seed fails open, so a portal that is up does not prove the row
changed.

### Record keys — `source: record` in the registry

<!-- The key list is generated from `source: record` in the registry; edit that. -->
--8<-- "assets/generated/fragments/record-keys.md"

For each of these keys SOPS holds a **copy** of a credential the app owns. Nothing in the tree writes
the value to the app, so storing a new value and deploying it rotates nothing: the pod rolls, and
the old credential still works. The registry marks them `source: record`.
`sync` never touches an existing entry, so the field survives it. Each has a different mechanism:

- `authelia_password` — the role renders the digest `authelia_password_argon2`, never this
  plaintext, so a changed `authelia_password` is inert on its own. A rotation mints the new
  digest and stores both, as *Authelia user passwords* above describes.
- `bazarr_api_key` — the tree holds two readers and no writer:
  `k8s/roles/monitor-bridge/defaults/main.yml:render_secrets` and the
  `bazarr-providers-check` Secret (`k8s/roles/bazarr/builder.py:providers_check_secret`).
  Regenerate it in Bazarr's Settings → General, store the new value, then land the PR, which
  deploys monitor-bridge and bazarr. Setting SOPS alone breaks the monitor-bridge checker with an
  HTTP 401 that reads as a monitoring fault, and leaves the daily providers check Failed on
  the same 401.
- `promote_token` — the GitHub `PROMOTE_TOKEN` repository secret holds the credential: a
  fine-grained token on DanielH2018/server and DanielH2018/dotfiles with Variables read and write, minted on the
  operator's account with a 90-day expiry. Nothing in the tree reads the SOPS copy; it exists
  so the audit tracks the expiry on the `external-90d` tier. The operator re-mints the token
  and re-sets both the repository secret and the SOPS copy together.

Verify against the app, not the deploy: a login, an API call, a monitor past its grace window.
`audit` cannot tell the cases apart — it derives `last_rotated` from the git history of
the stored value, so committing the copy advances the date either way. Before calling any
rotation done, grep the key across `k8s/`, `hosts/`, `estate/` and `scripts/`, and ask whether
a hit *writes* it to the app or only reads it; a single reader means SOPS is a record. Mark that key `source: record` in the
registry and add its mechanism bullet above.

## `external` — provider consoles (audit-only)

Mint a new value in the provider, then store it as *Rotating a value the cluster reads*, above,
shows:
- `cloudflare_dns_token`: Cloudflare dashboard → API Tokens (keep it **zone-scoped**: DNS
  edit + Zone read for the one zone — audit this scope when rotating).
- `*_discord_webhook*`: Discord → channel → Integrations → Webhooks → regenerate.
    - `discord_alert_webhook` has a second copy, the `DEPLOY_DISCORD_WEBHOOK`
      repository secret, which `promote.yml`'s `post` job reads for the stateful hold's post.
      A rotation re-sets that secret too, with `gh secret set DEPLOY_DISCORD_WEBHOOK -R
      DanielH2018/server` reading the new value from stdin (**operator-only**). A stale copy
      fails the next stateful hold's post red, with the hold already written.
    - A host reads some of them too, such as `monitor_discord_webhook_url`, which autoheal on
      `daniel-pi` reads through the package's Compose env file. *Rotating a value the cluster
      reads*, above, has the step for a host, and the host installs the new value when its
      package's next version lands.
- `mullvad_account`: Mullvad account panel. The value is all digits, so it has a Secret of its
  own, `qbittorrent-mullvad-account`, which `k8s/roles/qbittorrent/builder.py:pod_secret`
  writes. A rotation changes
  that one small Secret, which Flux applies once the change lands. Store it with `secret.py
  set`.
- `karakeep_anthropic_api_key`: Claude Console → API keys. **Scope the key to one workspace.**
  An organization-scoped key needs an `anthropic-workspace-id` header on every request, and
  Karakeep has no setting that sends one.
- `wireguard_peer_*`: Mullvad account panel / regenerate the WG key.
- `homelab_builder_github_token`: GitHub → Settings → Developer settings → Fine-grained
  tokens, owner DanielH2018, *Public repositories (read-only)*, no permissions. The
  host-package builder reads CI check runs with it, because its system user has no gh login
  and an anonymous read shares one quota per source IP with `await_ci.py`'s CI wait. A leaked
  copy reads only public data.
- `monitor_bridge_deploy_pipeline_github_token`: GitHub → Settings → Developer settings →
  Fine-grained tokens, named `homelab-deploy-pipeline-exporter`, owner DanielH2018, only the
  `server` repository, with *Actions* read and *Variables* read and no other permission.
  GitHub caps the display name at 40 characters, so it differs from the SOPS key. The
  deploy-pipeline exporter in monitor-bridge reads `DEPLOY_HOLD`, `PROD_DIGEST`
  and master's CI runs with it. It holds no write scope, so a leaked copy can neither clear a
  hold nor move a tag. *Rotating a value the cluster reads*, above, has the steps that carry a
  new token to monitor-bridge.

## `pinned` — DANGER, never `secret.py set` blindly

These encrypt/anchor existing data; swapping the value alone **loses data**.

### The safe-cutover discipline for any pinned rotation
A pinned secret anchors existing data, so treat rotation as a **staged cutover with a live fallback**,
never a swap (harness-engineering's consequential-operation state machine — verify the new path
before you destroy the old one):
1. **Back up the anchored data first** (snapshot `authelia/config/db.sqlite3` — a Longhorn
   snapshot of the authelia PVC, or `kubectl cp` the file out). This backup is the recovery
   path — keep it until step 5 passes.
2. **Re-key through the tool, not `secret.py set`** (`authelia storage encryption change-key`) so the data is re-anchored to the
   new value.
3. **Prove the new value opens the data BEFORE overwriting the old one.** **Whether you still
   hold a live fallback here depends on the tool, so check before you rely on one.** Some
   re-key tools leave the original artifact intact, and the old value still opens it.
   Authelia's `change-key` does not: it re-encrypts the SQLite database **in place**, so the
   instant it succeeds the old key opens nothing and the step-1 backup is the only way back.
   Assume in-place unless the tool documents otherwise.
4. **Only then** `secret.py set` the new value and redeploy the consumer.
5. **Verify live** (audit resets green, `SecretRotationAuditFailed` resolved, a real restore/login works) — and only
   after that delete the pre-rotation backup. If any step fails, restore the step-1 backup;
   see step 3 for why the old value itself may no longer be a fallback.

The failure this prevents: `secret.py set` first, redeploy, discover the data is now undecryptable — and
the only value that could open it has already been overwritten. The procedure below is a concrete
instance of this discipline, and the history entry shows the retirement variant:

- **HISTORY — `kopia_password`** was removed on 2026-08-13 (8edb11cd) and the kopia B2 repo it
  anchored was deleted after the first verified Longhorn-only nightly. The residual hidden
  object versions were hard-purged on 2026-08-14, so the value opens nothing
  ([ADR-0014](../adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md)). It is the worked
  example of a pinned secret leaving the registry: the anchored data is destroyed first, and
  only then does the key go. The B2 account keys are a separate thing and still live: they are
  Longhorn's backup-target credential, renamed `kopia_b2_*` to `longhorn_b2_*` on 2026-09-09.
- **`authelia_storage`** — the Authelia DB encryption key. It encrypts the TOTP secrets and
  WebAuthn credentials in `/config/db.sqlite3` on the authelia Longhorn PVC. A raw swap makes
  that database undecryptable, and code-server, n8n and longhorn are `two_factor` — so a
  botched rotation locks those three behind a challenge nobody can satisfy until every
  enrolment is redone. Snapshot the PVC in the Longhorn UI first.

  The container reads the current key from its mounted config. The new key travels over stdin to
  a shell in the container, because `sudo` and the API server both record the arguments of a
  `kubectl exec`. Run these on daniel-box, and **not from a Claude Code session** — a
  bash-input is transcribed, and a transcribed key is the exposure this file exists to prevent.

  The conditions above are gates, and they run as one script before the first command below:
  the registry row is still `pinned`, a hand-taken Longhorn snapshot of `authelia-config` is
  younger than two hours, Authelia has an available replica, and this shell is a plain one on
  daniel-box. The exit code names the first gate that refused (#2216, the shape
  `docs/recovery/upgrades/k3s-upgrade.md` set); exit 4 from a Claude Code session is the expected reading, and
  the three state gates still print their verdicts before it:

  ```bash
  uv run python scripts/deploy_tools/runbook_gates.py pinned-rotation
  ```

  ```bash
  NEW=$(openssl rand -hex 32)
  printf '%s\n' "$NEW" | sudo k3s kubectl -n homelab exec -i deploy/authelia -c authelia -- sh -c '
    IFS= read -r key
    authelia storage encryption change-key -c /secrets/configuration.yml --new-encryption-key "$key"'

  # must SUCCEED — the new key opens the data
  printf '%s\n' "$NEW" | sudo k3s kubectl -n homelab exec -i deploy/authelia -c authelia -- sh -c '
    IFS= read -r key
    authelia storage encryption check -c /secrets/configuration.yml --encryption-key "$key"'

  # must FAIL — the config still carries the old key, which should now open nothing
  sudo k3s kubectl -n homelab exec deploy/authelia -c authelia -- \
    authelia storage encryption check -c /secrets/configuration.yml
  ```

  Take both halves of that pair. A `check` observed only succeeding does not show that
  `change-key` did anything; the second command failing is the evidence that it did.

  Between `change-key` and the redeploy, the database is on the new key while the running pod's
  config still carries the old one, so TOTP verification is broken. Keep the gap short. The
  redeploy is also a real SSO outage for everything behind the Authelia middleware, because the
  Deployment is `replicas: 1` with `strategy: Recreate`.

  Verify with a **TOTP challenge, not a login** — a password login succeeds without the storage
  key ever being read.

- **`pi_wireguard_private_key` and `pi_wireguard_peers`** — the server key and the device list
  of daniel-pi's backup VPN (`hosts/components/pi-wireguard/`). They hold no data, but every
  device's config names the server's public key and its own `PresharedKey`. A new server key
  cuts every device off until each one has a new config. Rotate only from the LAN, with every
  device at hand.

After any rotation, run `audit` to confirm the secret's window resets (green), and watch
`SecretRotationAuditFailed`, which reads the daily audit's verdict.
