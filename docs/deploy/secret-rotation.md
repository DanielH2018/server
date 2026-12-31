# Secret Rotation

Each secret has a file of its own under `secrets/values/`. A plaintext registry
(`secrets/secret_rotation.yml`) and the tool `scripts/secrets_mgmt/secret_rotation.py` track their
rotation. A daily server timer (`homelab-secret-rotation-audit.timer`, the `secret-rotation`
component of the `homelab-daniel-box` package) writes the `secret-rotation-audit` textfile verdict.
`CheckFailed` for check `secret-rotation-audit` pages when any secret is past its per-tier window, or when a
secret has a file but no registry row. `CheckNotReporting` pages when
no verdict has arrived for 25 hours.

Due dates are **staggered** by a deterministic per-name offset, so the registered secrets
come due a few at a time across the year — never all on one day. The offset lives in the
due-date calculation rather than in `last_rotated`, which is what makes it survive a
rotation: a batch stored on one day carries one date, and a batch
that shared its stamp would otherwise share its next due date too. The offset only ever
pulls a due date **earlier** than the tier cadence below, never later. The
[Secrets reference](../reference/secrets.md) lists them, with each one's tier and due date.

## Daily use

```bash
uv run python scripts/secrets_mgmt/secret_rotation.py audit    # what's due / overdue, by tier
uv run python scripts/secrets_mgmt/secret_rotation.py sync     # after removing a secret
```

`secret.py set` writes the (git-tracked) registry as it stores a value, so **commit the registry
with the secret's file**. A new name gets a row dated today. A file rewritten for the same
readers moves its row to today. A new file for a name that has a row, as after `rename`, leaves
the date, and so does a change of readers. `sync` deletes the row of a secret that has no file,
and adds a row for a secret that has none. The audit and the
[Secrets reference](../reference/secrets.md) both read their dates from the registry alone, and
neither writes it.

`audit --check`, which the `secret-rotation-registry-sync` hook runs, fails when a secret has no
row, when a row names no secret, and when a row's tier is not in the table below.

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

`set` reads no stored value, so two cases need a look. A `set` that repeats the same value
moves the secret's date. A `set` that changes the value and the readers at once leaves the
date, and `secret_rotation.py record` sets it.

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

1. Store the new value (*Storing a value from a prompt*, above), commit the secret's file and
   the registry, and open the PR.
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
1. Run `uv run python scripts/secrets_mgmt/secret_rotation.py rename <old> <new>`, which moves the
   registry row to the new name with its date and tier. Run it before `secret.py set`, which would
   add a row for the new name dated today.
1. Store the value under the new name (*Storing a value from a prompt*, above), and delete the
   old name's file. To carry the value over without showing it (**operator-only**), run this and
   then delete the old file. For a `.sops.bin` file, extract `["data"]`:

    ```bash
    sops -d --extract '["<old>"]' secrets/values/<old>.sops.env | uv run python scripts/secrets_mgmt/secret.py set <new>
    ```

The same command with one name in both places stores a secret again after it gains or loses a
reader.

`set` leaves the date of a row whose file is new, so the secret's clock does not reset. Prove it
with `secret_rotation.py audit --check` (registry drift) and `audit` (the date held).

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
and re-runs every verify Job. Dropping one age recipient this way once restarted about 60
services at once. Schedule such a change, and land it alone while the hosts are idle.

The operator chose this cost over a keyed hash of the plaintext. The `# DECIDED:` marker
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

### Replacing daniel-box's key

daniel-box holds one keypair in two files: `~/.config/sops/age/keys.txt`, which the operator's
`sops` reads, and `/etc/homelab/age.key`, which the host reads. `sops` tries each key in a file in
turn, so both files hold the old and the new key until the change has landed. Every step is
**operator-only** and runs on daniel-box, in order. The steps have not been drilled.

For a daniel-box that has lost its key, follow
[Re-keying a rebuilt daniel-box](../recovery/break-glass.md#re-keying-a-rebuilt-daniel-box) instead.

1. To add a new key below the old one, run:

    ```bash
    (umask 077; age-keygen >> ~/.config/sops/age/keys.txt)
    sudo install -o root -g root -m 0600 ~/.config/sops/age/keys.txt /etc/homelab/age.key
    age-keygen -y ~/.config/sops/age/keys.txt
    ```

    The last command prints two public keys, the old one first. The first must match the
    `daniel-box` line of `secrets/.sops.yaml`.

1. On a branch, replace the old public key with the new one in the list, then in every file. Run
   both commands from `secrets/`:

    ```bash
    sed -i 's/<old key>/<new key>/' .sops.yaml
    grep -rl <old key> . | while read -r file; do sops rotate -i --add-age <new key> --rm-age <old key> "$file"; done
    ```

    Go on only when `grep -rl <old key> .` prints nothing and
    `uv run python scripts/secrets_mgmt/secret.py check` passes.

1. Land the PR alone with `land.sh`. Then wait until daniel-box has installed the host package
   built from the merge.
1. To remove the old private key from both files, run:

    ```bash
    sed -i '1,/^AGE-SECRET-KEY-/d' ~/.config/sops/age/keys.txt
    age-keygen -y ~/.config/sops/age/keys.txt
    sudo install -o root -g root -m 0600 ~/.config/sops/age/keys.txt /etc/homelab/age.key
    ```

    Run the last command only when the second prints the new public key and nothing else.

1. To check that the new key opens the files, run the one-value decrypt in step 6 of
   [the annual drill](../recovery/break-glass.md#annual-drill).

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

<!-- Cadences and counts are generated from DEFAULT_TIER_DAYS and the registry; edit those. -->
--8<-- "assets/generated/fragments/secret-tiers.md"

- `assisted` — app passwords, API keys and OIDC secrets. An app-side step, below.
- `internal` — app-issued like `assisted`, with no reminder. A secret belongs here only when no
  provider issued it **and** nothing accepts it from the internet without Authelia. When either
  half is in doubt, leave it on `assisted`. The operator chose this on 2026-12-23. Its cost is
  that a value which leaks unnoticed stays valid for longer. The Wi-Fi password is here too: it is
  not app-issued, but it works only within radio range. `mullvad_account` is the other exception.
  Mullvad issued it and accepts it from the internet, but an account number has no routine
  rotation: Mullvad changes one only on request, so a yearly reminder would have no step to run.
- `external` — a key that a provider's console issues, such as Cloudflare DNS, the Discord
  webhooks, GitHub, Riot and Anthropic. Mint it in the console. Some provider keys are on
  `assisted`, which has the same yearly date.
- `external-90d` — provider-managed like `external`, minted with a 90-day expiry, such as
  the promote workflow's `PROMOTE_TOKEN`. The audit flags the copy before the token expires.
- `pinned` — **must not be naively swapped**. The special procedure, below.
- `ignore` — a value nobody rotates by itself. Some are not secret: usernames, app and account
  IDs, the R2 bucket name, the B2 endpoint. The others change only with the credential they belong
  to, which has a row of its own: the key ID of an access key, and the digest of a password or an
  OIDC client secret. Rotating that credential replaces both values. `domain` left the store on
  2026-10-15 and is a variable in `estate/vars.yml`.

`secret.py set` and `sync` give a newly registered key its tier from one name rule in
`scripts/secrets_mgmt/secrets_lib/secret_classify.py`: `*_user` and `*_username` are `ignore`,
and every other key is `assisted`. A key that belongs in any other tier, or in `ignore` under
another name, gets it by an edit to its `tier` in the registry after that, and both preserve the
edit. No job rotates a secret unattended. `audit --check` refuses a row whose tier is not in the table above, so a
hand edit cannot register a tier that nothing audits.

### When a secret may be `internal`

A service that takes logins from the internet without Authelia keeps its secrets on `assisted`:
Authelia itself, Home Assistant, Jellyfin, LiveSync, Karakeep and Valheim. `auth_exempt` in
`k8s/services.yml` marks most such services, and a role's builder adds the path-only exceptions.
A change that opens a service this way moves its secrets from `internal` back to `assisted` in
the same PR.

## How to rotate each dated secret

A dated secret is one on a tier with a reminder. `internal` and `ignore` have none.

| Secret | How |
|---|---|
| `authelia_password`, `authelia_claude_password`, `authelia_agent_password`, `authelia_claude_unix_password` | [Authelia user passwords](#authelia-user-passwords-mint-the-digest-then-store-both) |
| `authelia_claude_totp_secret` | The last paragraph of [Authelia user passwords](#authelia-user-passwords-mint-the-digest-then-store-both) |
| `grafana_oidc_client_secret`, `headlamp_oidc_client_secret`, `qui_oidc_client_secret` | [OIDC client secrets](#oidc-client-secrets-mint-the-digest-then-store-both) |
| `authelia_secret`, `authelia_oidc_hmac_secret`, `authelia_oidc_rsa_key_content`, `calendar_1`, `calendar_2` | [`assisted`](#assisted-app-issued-regenerate-in-the-app-then-update-sops) |
| `homelab_mcp_token`, `livesync_db_password`, `livesync_sync_token` | A new random value, land it, then set it on every client that [`assisted`](#assisted-app-issued-regenerate-in-the-app-then-update-sops) names |
| `calendar_4` | The address of the gist that holds the Obsidian calendar. Store the new address and land it |
| `claude_ha_token`, `monitor_bridge_ha_token`, `prometheus_ha_token`, `airflow_ha_token` | A new long-lived token in Home Assistant under the same user, which [Host bring-up](../recovery/host-bring-up.md) names. Land it, then delete the old token |
| `airflow_github_token` | A new fine-grained token with the access that `k8s/roles/airflow/CLAUDE.md` lists. Land it, then delete the old token |
| `monitor_bridge_deploy_pipeline_github_token`, `homelab_builder_github_token`, `cloudflare_dns_token`, `karakeep_anthropic_api_key`, `discord_alert_webhook`, `monitor_discord_webhook_url` | [`external`](#external-provider-consoles-audit-only) |
| `renovate_agent_gh_token`, `renovate_agent_gh_read_token`, `renovate_agent_claude_oauth_token` | [The Renovate agent's arming checklist](../repo/renovate/renovate-agent-bounds-and-digest.md#arming-it) |
| `claude_code_agent_gh_token`, `claude_code_triage_claude_oauth_token` | [Claude runs as its own user](../claude/sessions/claude-agent-user.md) |
| `promote_token` | [Keys that SOPS only copies](#keys-that-sops-only-copies) |
| `flux_github_app_private_key` | A new private key in the GitHub App's settings. Pipe the file into `secret.py set` and land it |
| `cloudflare_analytics_token`, `uptimerobot_api_key`, `healthchecks_api_read_only_key` | A new key with the access that [How Monitor Bridge Works](../monitoring/observability/monitor-bridge-internals.md) names. Land it, then delete the old key |
| `healthchecks_ping_key` | A new ping key for the Healthchecks.io project. Land it. Each host installs it with its next package version |
| `r2_secret_access_key`, `longhorn_b2_application_key` | A new key for the same bucket. Store its key ID too (`r2_access_key_id`, `longhorn_b2_key_id`) and land both |
| `riot_api_key` | A new key in Riot's developer portal. Land it |
| `karakeep_nextauth_secret` | A new random value. Land it |
| `karakeep_python_api_key`, `karakeep_homepage_api_key` | A new API key in Karakeep. Land it, then delete the old key |
| `valheim_server_pass` | A new join password. Land it, and tell the players |
| `soulseek_password` | Change the Soulseek account's password, then store it and land it |
| `smtp_notify_app_password` | A new app password on the sending Google account. Land it, then revoke the old one |
| `slskd_wireguard_private_key`, `wireguard_interface_private_key` | [The download pods' Mullvad keys](#the-download-pods-mullvad-keys) |
| `authelia_storage`, `zigbee_network_key`, `livesync_e2ee_passphrase` | [`pinned`](#pinned-danger-never-secretpy-set-blindly) |
| `pi_wireguard_private_key`, `pi_wireguard_peers` | [The home VPN's server keys](#the-home-vpns-server-keys) |

To store a value and land it, take the steps of
[*Rotating a value the cluster reads*](#rotating-a-value-the-cluster-reads).

## `assisted` — app-issued (regenerate in the app, then update SOPS)

An `internal` secret is rotated the same way.

General shape: regenerate the credential **in the app**, then take the steps of *Rotating a value
the cluster reads*, above. The landing restarts every consumer in the tree, a host's included.
Examples:

- `*_api_key` (sonarr/radarr/prowlarr): Settings → General → regenerate API key.
- `lidarr_api_key`: no app step, because Lidarr takes its key from SOPS. Run
  `openssl rand -hex 16 | uv run python scripts/secrets_mgmt/secret.py set lidarr_api_key`, and
  land it. The `prowlarr-app-keys` job updates Prowlarr's copy.
- `calendar_1` and `calendar_2`, the Google Calendar feeds: in Google Calendar, open the
  calendar's settings, then *Integrate calendar*, and reset the `Secret address in iCal format`.
  Store the new address as *Rotating a value the cluster reads* shows. The old address stops
  working at the reset, so the feed cannot load until the change lands. The landing restarts
  ical-proxy.
- `mullvad_account`: if the number leaks, ask Mullvad support to change it. The value is all
  digits, so it has a Secret of its own, `qbittorrent-mullvad-account`, which
  `k8s/roles/qbittorrent/builder.py:pod_secret` writes. Store the new number with `secret.py set`
  and land it. qbittorrent and slskd both restart, and each sends its device key under the new
  number (*The download pods' Mullvad keys*, below).
- **Other apps store copies in their own settings.** No deploy reaches those copies, except
  Prowlarr's application keys. `consumers.OUTSIDE_THE_TREE` lists the keys of the other copies,
  so a landing that rotates one ends `needs-manual-apply`. Each entry below says what to do.
  - Prowlarr holds `sonarr_api_key`, `radarr_api_key` and `lidarr_api_key` in its application
    entries. The `prowlarr-app-keys` job updates those entries by itself, so Prowlarr needs no
    hand step.
  - Maintainerr keeps its own copy of `sonarr_api_key` and `radarr_api_key`. After rotating
    either, change it by hand on Maintainerr's Settings page.
  - Sonarr, Radarr and Lidarr hold `prowlarr_api_key` in every indexer Prowlarr synced to
    them. After rotating it, run Prowlarr → Settings → Apps → Sync App Indexers. Then check
    that `probe.py arr <app> indexerstatus` reports no failing indexer in each app.
  - Sonarr, Radarr and Lidarr hold `qbittorrent_password` in their download client entry, and `qui`
    holds it in its qBittorrent instance. After rotating it, set it in each app under
    `Settings → Download Clients → qBittorrent → Password`, and in `qui` on that instance.
  - Home Assistant's MQTT integration holds `mqtt_password`, and its NUT integration holds
    `nut_ha_password`. Both are config entries created through its UI. After rotating either,
    set it under Settings → Devices & services → that integration → Reconfigure.
  - Each Obsidian LiveSync client holds `livesync_db_password` and `livesync_sync_token` in the
    plugin's settings on its own device. After rotating either, enter it on every device.
  - The CrowdSec LAPI holds `crowdsec_k8s_bouncer_api_key` and `crowdsec_k8s_agent_password`
    in its registrations. The CrowdSec bullet below gives the wait that lets the new
    bouncer key register, and the deletes that let the agents re-register.
  - Each MCP client registered with homelab-mcp holds `homelab_mcp_token` in its own Claude
    configuration. The operator's desktop is one. After rotating it, set the new token on each
    client.
  - n8n holds no copy of a SOPS key: its Google Calendar and Gmail credentials are OAuth2
    grants. A credential added to n8n that copies a SOPS key gets an `OUTSIDE_THE_TREE` row.
- `k3s_readonly_token`: the token of the cluster's read-only ServiceAccount
  (`homelab-readonly` in `kube-system`), which `homelab-k3s-restart` loads to read the API and
  `homelab-k3s-kubeconfig` writes into the read-only `~/.kube/config` on daniel-box and
  daniel-server. It is non-expiring, so rotating it means deleting the ServiceAccount's token
  Secret and reading the
  recreated value with `sudo k3s kubectl -n kube-system get secret homelab-readonly-token -o
  jsonpath='{.data.token}' | base64 -d`, which is **operator-only**. Then store the new value
  with `secret.py set k3s_readonly_token` and commit it with the registry. `homelab-k3s-restart` reads the credential at its next window. On each node,
  reconcile restarts `homelab-k3s-kubeconfig` when the package lands, because the unit is a
  dependent of the `k3s/readonly-token` output. Plain `kubectl` and the backup-health reader
  get 401 between the deletion and that restart.
- `mqtt_password_hash` and `mqtt_agent_password_hash`: `mosquitto_passwd` writes a
  `username:hash` line. Store only the part after the first `:`, because the builder prepends
  the username itself. `secret.py set` refuses either hash when it holds a colon. The
  claude-code host component renders the plaintext `mqtt_agent_password` into
  `/etc/homelab/mqtt-agent.json` on both hosts, so set it in the same PR as its hash.
- **CrowdSec bouncer keys** (`crowdsec_k8s_bouncer_api_key`, the cluster edge's — the only
  bouncer) and the agent password
  (`crowdsec_k8s_agent_password`, shared by the traefik and authelia sidecar agents and the `crowdsec-verify` machine).
  The single LAPI lives in the cluster. Bouncer registration is DECLARATIVE —
  the engine reads `BOUNCER_KEY_*` from its env rather than running `cscli`. Agent
  registration is not: the LAPI pod's `lapi-register` initContainer runs `cscli machines add`
  on every pod start, and adds a machine only when it is absent. It passes no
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
  The `traefik-precheck` Job prevents that. It runs after `crowdsec`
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

  Verify after: `sudo k3s kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli bouncers list`
  (fresh `last_pull`) and a `kubectl -n homelab logs deploy/traefik` free of LAPI 403s.

- `grafana_admin_password` and `pihole_password`: no app step. Store the new value and land it.
  Each start sets the app's password from the stored value, so a change made in the app does not
  last.
- The Postgres passwords of airflow and sports-db: store and land, then run `ALTER ROLE ... PASSWORD`
  in the pod (`k8s/roles/airflow/CLAUDE.md`, `k8s/roles/sports-db/CLAUDE.md`).
- Any other `*_password`: change it in the app too.
- The machine keys, the `ubuntu` user's `id_ed25519` on daniel-box and on daniel-server, are
  not in SOPS. To rotate one, generate the new keypair on its node and commit the public half
  as that node's `ssh_machine_key` in `hosts/<node>/vars.yml`. Each host the key logs in to
  pins it with `from=` through a `lines:` entry in its own `package.yml`, anchored on the key
  itself. A new key therefore adds a new line and leaves the old one, which you remove from
  each host's `authorized_keys` by hand once the new version installs.
  `hosts/tests/host_config/test_ssh_machine_keys_pinned.py` names the hosts each key logs in
  to. daniel-box's key also logs in as the `claude` agent user on daniel-box and daniel-server.
  `claude-agent-setup` writes that user's whole `authorized_keys`, so the new version replaces
  the old line there.
- `authelia_oidc_rsa_key_content`: generate a new RSA private key in PEM form, such as with
  `openssl genrsa 4096`, and pipe it into `secret.py set`. The value is multi-line, so it has a
  Secret of its own, `authelia-oidc-jwk`, rendered from
  `k8s/roles/authelia/builder.py`. A rotation changes that one
  small Secret. Authelia reads the key from
  the mounted file through its `template` config filter, so the landing must roll the pod. The
  `checksum/restart` annotation the renderer stamps does, because it hashes the secret's
  ciphertext. The key's `kid` changes with it: each relying party re-fetches the JWKS, and
  tokens signed with the old key stop verifying, so users sign in again. Rotate in an SSO window.
- `authelia_secret`: rotating forces all users to re-login (not breaking).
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
`authelia_password` pairs with `authelia_password_argon2`, and `authelia_claude_password`,
`authelia_agent_password` and `authelia_claude_unix_password` pair with their `_argon2` keys the
same way.
`k8s/roles/authelia/templates/config/users_database.yml.j2` reads only the digests. A changed
plaintext alone therefore changes no login. `secret.py set` refuses a malformed `_argon2` digest
and a `:` in `mqtt_password_hash`, and names the key only. It cannot check that a digest matches
its plaintext. This procedure does.

Each step handles a plaintext password, so the whole procedure is **operator-only**. Run it in a
worktree on a branch, never in the primary checkout. Below, `KEY` stands for the plaintext's
SOPS name.

1. Set the new plaintext with `secret.py set "$KEY"`.
2. Mint and validate the digest in a one-shot pod, because daniel-box has no Docker. The
   plaintext travels over stdin, so it never reaches the pod spec. The flags match the hashing
   block in `configuration.yml.j2`, and `secret.py set` refuses a digest minted with other
   parameters (`scripts/secrets_mgmt/value_rules.py:ARGON2_DIGEST`). The image is the one `authelia_k8s_image` names in the role's `defaults/main.yml`.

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

3. Commit the plaintext's file, the digest's file and the rotation registry in one commit,
   then open the PR.
4. Run `land.sh` without `--tags`. Flux owns authelia, and no local script applies it. `land.sh`
   waits on the `cluster-vars` Kustomization, which carries each secret's file, and on every
   Kustomization that depends on it. The renderer stamps a `checksum/restart` annotation
   on the authelia pod, which hashes the ciphertext of each key its Secret references.
   The portal therefore rolls in the revision that carries the new value.
   For a `claude-unix` rotation, the same landing ships both halves: Flux applies the digest,
   and daniel-box's host package installs the plaintext. The two do not apply together. A new
   login by that account fails from the moment either half applies until both have, and a saved
   session keeps working. `ui_login.py` waits five minutes after a refused password, so the
   retries cause no ban. If the authelia deploy fails, the host package may already have
   installed the new plaintext, which the old digest refuses. Then fix the deploy or roll back.
   For a `claude-agent` rotation, `ui_login.py` reads the plaintext from its own checkout, so a
   worktree older than the merge logs in again only once it has master.
5. Log in as the rotated user.

**To roll back a rotation,** revert the rotation commit, which restores both encrypted values
together. The revert is a secrets-only PR too, so land it as in step 4.

**`authelia_claude_totp_secret` follows the same path without the minting step.** Set it with
`secret.py set`, and land as in step 4. The changed `authelia-config`
Secret rolls the portal, and the `seed-claude-totp` init container re-seeds claude-ui's TOTP row
on the new pod's start. Then run `uv run pytest -m ui -k two_factor`; a code derived from the
new secret has to pass. The seed fails open, so a portal that is up does not prove the row
changed.

### OIDC client secrets — mint the digest, then store both

The `grafana`, `headlamp` and `qui` clients each have two SOPS keys: the plaintext, which the app
reads, and `<key>_hash`, the pbkdf2 digest Authelia reads. The keys are
`grafana_oidc_client_secret`, `headlamp_oidc_client_secret` and `qui_oidc_client_secret`. The
procedure is **operator-only**, because it decrypts. Below, `KEY` stands for one of those names.

1. Set a new plaintext:
   `openssl rand -hex 32 | uv run python scripts/secrets_mgmt/secret.py set "$KEY"`.
2. Mint and validate the digest in a one-shot pod, as for a user password:

   ```bash
   sops -d --extract "[\"$KEY\"]" "secrets/values/$KEY.sops.env" \
     | sudo k3s kubectl -n homelab run authelia-mint --rm -i --attach --quiet \
         --restart=Never --image="<authelia_k8s_image>" --command -- sh -c '
       IFS= read -r pw
       d=$(authelia crypto hash generate pbkdf2 --variant sha512 --password "$pw" \
           | grep -o "\$pbkdf2-sha512\$[^[:space:]]*")
       authelia crypto hash validate --password "$pw" -- "$d" \
         | grep -qx "The password matches the digest." && printf "%s\n" "$d"' \
     | grep -x '\$pbkdf2-sha512\$[0-9]*\$[A-Za-z0-9+./]*\$[A-Za-z0-9+./]*' \
     | uv run python scripts/secrets_mgmt/secret.py set "${KEY}_hash"
   ```

3. Commit both files and the rotation registry in one commit, open the PR and run `land.sh`.
4. Sign in to the app through Authelia.

### Keys that SOPS only copies

For each key below SOPS holds a **copy** of a credential the app owns. Nothing in the tree writes
the value to the app, so storing a new value and deploying it rotates nothing: the pod rolls, and
the old credential still works. Each has a different mechanism:

- `authelia_password` — the role renders the digest `authelia_password_argon2`, never this
  plaintext, so a changed `authelia_password` is inert on its own. A rotation mints the new
  digest and stores both, as *Authelia user passwords* above describes.
- `promote_token` — the GitHub `PROMOTE_TOKEN` repository secret holds the credential: a
  fine-grained token on DanielH2018/server and DanielH2018/dotfiles with Variables read and write, minted on the
  operator's account with a 90-day expiry. Nothing in the tree reads the SOPS copy; it exists
  so the audit tracks the expiry on the `external-90d` tier. The operator re-mints the token
  and re-sets both the repository secret and the SOPS copy together.

Verify against the app, not the deploy: a login, an API call, a monitor past its grace window.
`audit` cannot tell the cases apart, because `set` dates the copy whether or not the app
took the value. Before calling any
rotation done, grep the key across `k8s/`, `hosts/`, `estate/` and `scripts/`, and ask whether
a hit *writes* it to the app or only reads it. A single reader means SOPS holds a copy, so add
its mechanism bullet above.

## `external` — provider consoles (audit-only)

Mint a new value in the provider, then store it as *Rotating a value the cluster reads*, above,
shows:

- `cloudflare_dns_token`: Cloudflare dashboard → API Tokens (keep it **zone-scoped**: DNS
  edit + Zone read for the one zone — audit this scope when rotating).
- `*_discord_webhook*`: in Discord, open the channel's Integrations → Webhooks, make a new webhook
  and copy its URL. Store and land it, check that a message arrives, then delete the old webhook.
  After a leak, delete the old one first and accept that the channel is silent until the landing
  ends.
    - `discord_alert_webhook` has a second copy, the `DEPLOY_DISCORD_WEBHOOK`
      repository secret, which `promote.yml`'s `post` job reads for the stateful hold's post.
      A rotation re-sets that secret too, with `gh secret set DEPLOY_DISCORD_WEBHOOK -R
      DanielH2018/server` reading the new value from stdin (**operator-only**). A stale copy
      fails the next stateful hold's post red, with the hold already written.
    - A host reads some of them too: `secret_rotation.py consumers <name>` names it. *Rotating a value the cluster
      reads*, above, has the step for a host, and the host installs the new value when its
      package's next version lands.
- `karakeep_anthropic_api_key`: Claude Console → API keys. **Scope the key to one workspace.**
  An organization-scoped key needs an `anthropic-workspace-id` header on every request, and
  Karakeep has no setting that sends one.
- `wireguard_interface_private_key` and `slskd_wireguard_private_key`: the download pods'
  Mullvad device keys. Follow *The download pods' Mullvad keys*, below.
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

### The download pods' Mullvad keys

qbittorrent uses `wireguard_interface_private_key`, and slskd uses
`slskd_wireguard_private_key`. Each key is one device on the Mullvad account.

At each start, the pod's VPN sidecar sends Mullvad the account number and the public half of the
stored key. Mullvad adds a key it does not know as a new device when the account has a free
device slot, so you create no device by hand. When no slot is free, Mullvad refuses the key. The
tunnel then stays down, the app does not start, and the sidecar tries again about every 5
minutes.

Rotate one pod at a time. Every step is **operator-only**. The commands below are qbittorrent's;
for slskd, use `deploy/slskd` and `slskd_wireguard_private_key`.

1. Note the public key the pod uses, so that you can tell its old device apart:

   ```bash
   sudo k3s kubectl -n homelab exec deploy/qbittorrent -c wireguard -- wg show wg0 public-key
   ```

2. On Mullvad's account page, free a device slot: remove a device that nothing uses.
3. Make the new key and store it in one command, so that the key never shows:

   ```bash
   ssh daniel-pi0 wg genkey | uv run python scripts/secrets_mgmt/secret.py set wireguard_interface_private_key
   ```

4. Commit and land it, as *Rotating a value the cluster reads* describes. The pod restarts,
   and Mullvad adds the new key.
5. When the pod is Ready, run the command of step 1 again and check that it prints another key.
   Then remove the old device on the account page. Do not remove it earlier: a pod that restarts
   on the old key adds the device again. The device name that is new on the account page belongs
   to this pod, so note it for the next rotation.

If every device is in use, remove the pod's own device at step 2. Its tunnel stays down until the
new key lands. A restart of the old pod in between takes the slot back. If the new pod does not
become Ready, remove that device again, and the sidecar registers the new key on its next try.

## `pinned` — DANGER, never `secret.py set` blindly

These encrypt/anchor existing data; swapping the value alone **loses data**.

### The safe-cutover discipline for any pinned rotation
A pinned secret anchors existing data, so treat rotation as a **staged cutover with a live fallback**,
never a swap (harness-engineering's consequential-operation state machine — verify the new path
before you destroy the old one):

1. **Back up the anchored data first** (snapshot `authelia/config/db.sqlite3` — a Longhorn
   snapshot of the authelia PVC). This backup is the recovery path — keep it until step 5 passes.
2. **Re-key through the tool, not `secret.py set`** (`authelia storage encryption change-key`) so the data is re-anchored to the
   new value.
3. **Prove the new value opens the data BEFORE overwriting the old one.** **Whether you still
   hold a live fallback here depends on the tool, so check before you rely on one.** Some
   re-key tools leave the original artifact intact, and the old value still opens it.
   Authelia's `change-key` does not: it re-encrypts the SQLite database **in place**, so the
   instant it succeeds the old key opens nothing and the step-1 backup is the only way back.
   Assume in-place unless the tool documents otherwise.
4. **Only then** land the new value, which waits on an open PR.
5. **Verify live** (audit resets green, the audit's `CheckFailed` resolved, a real restore/login works) — and only
   after that delete the pre-rotation backup. If any step fails, restore the step-1 backup;
   see step 3 for why the old value itself may no longer be a fallback.

The failure this prevents: land the new value first, and discover the data is now undecryptable — and
the only value that could open it has already been overwritten. The procedure below is a concrete
instance of this discipline, and the history entry shows the retirement variant:

- **HISTORY — `kopia_password`** was removed on 2026-08-13 (8edb11cd) and the kopia B2 repo it
  anchored was deleted after the first verified Longhorn-only nightly. The residual hidden
  object versions were hard-purged on 2026-08-14, so the value opens nothing
  ([Longhorn Replaces Kopia for Backups](../adr/0014-kopia-retired-longhorn-owns-the-b2-credentials.md)). It is the worked
  example of a pinned secret leaving the registry: the anchored data is destroyed first, and
  only then does the key go. The B2 account keys are a separate thing and still live: they are
  Longhorn's backup-target credential, renamed `kopia_b2_*` to `longhorn_b2_*` on 2026-09-09.
- **`authelia_storage`** — the Authelia DB encryption key. It encrypts the TOTP secrets and
  WebAuthn credentials in `/config/db.sqlite3` on the authelia Longhorn PVC. A raw swap makes
  that database undecryptable, and Authelia then refuses to start, so a botched rotation closes
  every page behind Authelia. If the enrolments are lost, every `two_factor` page stays closed
  until you register a second factor again. Snapshot the PVC in the Longhorn UI first.

  The container reads the current key from its mounted config. The new key travels over stdin to
  a shell in the container, because `sudo` and the API server both record the arguments of a
  `kubectl exec`. Run these on daniel-box, and **not from a Claude Code session** — a
  bash-input is transcribed, and a transcribed key is the exposure this file exists to prevent.

  1. In a plain terminal on daniel-box, in a worktree on a new branch, make and store the key:

      ```bash
      NEW=$(openssl rand -hex 32)
      printf '%s\n' "$NEW" | uv run python scripts/secrets_mgmt/secret.py set authelia_storage
      ```

      Commit the secret's file and the registry, open the PR and wait for green CI. Do not merge.
      The live pod still has the old key.

  1. Take the Longhorn snapshot, and run the gates. The gates check that the registry row is still
     `pinned`, that a hand-taken snapshot of `authelia-config` is younger than two hours, that
     Authelia has an available replica and that this shell is a plain one on daniel-box. The exit
     code names the first gate that refused. Exit 4 from a Claude Code session is the expected
     reading.

      ```bash
      uv run python scripts/deploy_tools/runbook_gates.py pinned-rotation
      ```

  1. In the same terminal, with the same `$NEW`, re-key and check:

      ```bash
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

  1. Run `land.sh` at once. Until it ends, sign-in codes fail, and any restart of the pod keeps
     Authelia down, which closes every page behind it. Landing the new key brings it back. If that
     cannot be done, restore the snapshot. The redeploy is also a real SSO outage for everything
     behind the Authelia middleware, because the Deployment is `replicas: 1` with
     `strategy: Recreate`.
  1. Verify with a **TOTP challenge, not a login** — a password login succeeds without the storage
     key ever being read.

- **`zigbee_network_key`** — the Zigbee network's key. A new key makes a new network, so every
  light, sensor and switch must be paired again. Change it only after a leak.
- **`livesync_e2ee_passphrase`** — it encrypts the notes. It changes in the Self-hosted LiveSync
  plugin on every device and in SOPS together, and the notes are encrypted again. vault-mcp reads
  the same value, so its settings must equal the clients'. Read the plugin's own instructions for
  the order before you start. These steps have not been run here.
- **`pi_wireguard_private_key` and `pi_wireguard_peers`** — the server key and the device list
  of daniel-pi0's backup VPN (`hosts/components/pi-wireguard/`). They hold no data, but every
  device's config names the server's public key and its own `PresharedKey`. A new server key
  cuts every device off until you set it up again (*The home VPN's server keys*, below).

After any rotation, run `audit` to confirm the secret's window resets (green), and watch
`CheckFailed`, which reads the daily audit's verdict.

## The home VPN's server keys

The two VPNs each have a server key. Every device's config names the server's public key, so
**after a server key changes, you must set up every device of that VPN again.** Work on the home
LAN with every device at hand, and change one VPN at a time, so that the other one stays as a
way in from outside. Every step is **operator-only**.

### wg-easy

wg-easy keeps its server key in its own database, `/etc/wireguard/wg-easy.db` on the
`wg-easy-config` claim. SOPS does not hold it, and neither the admin page nor `cli` changes it.
wg-easy makes a key pair when it starts on an empty database. An empty database also has no
devices, admin account or settings. These steps have not been run here.

1. In the Admin Panel, note the settings, such as the host, port, DNS and allowed IPs. Note each
   client's name.
2. Move the database aside and restart wg-easy. The restart drops every device on this VPN.

   ```bash
   sudo k3s kubectl -n homelab exec deploy/wg-easy -c wg-easy -- mv /etc/wireguard/wg-easy.db /etc/wireguard/wg-easy.db.old
   sudo k3s kubectl -n homelab rollout restart deploy/wg-easy --field-manager=homelab-operator
   ```

3. Open `wg-easy.local.<domain>` at once and finish the setup wizard. Until you do, the first
   person to open the page sets the admin password.
4. In the Admin Panel, enter the settings from step 1.
5. Set up every device again as a new client:
   [a computer](../edge/wireguard-private-homelab-access.md#a1-get-a-client-config-you-in-a-browser)
   or [a phone](../edge/wireguard-private-homelab-access.md#part-b-mobile-one-vpn-at-a-time).
6. When every device connects from outside, delete the old database, which holds the old keys:
   `sudo k3s kubectl -n homelab exec deploy/wg-easy -c wg-easy -- rm /etc/wireguard/wg-easy.db.old`.

To go back before step 6, move `wg-easy.db.old` over `wg-easy.db` with the first command of step
2, its two paths swapped, then run the second command again.

### daniel-pi0's backup VPN

The server key is the secret `pi_wireguard_private_key`. The device list,
`pi_wireguard_peers`, holds each device's public key and `PresharedKey`, which stay valid.

1. Make the new key and store it:

   ```bash
   ssh daniel-pi0 wg genkey | uv run python scripts/secrets_mgmt/secret.py set pi_wireguard_private_key
   ```

2. Commit and land it, as *Rotating a value the cluster reads* describes. The Pi restarts
   its VPN when it installs the key, and from then no device connects.
3. Set up every device again. In the device's WireGuard app, replace the server's public key with
   the one this prints. The device's own key and address stay.

   ```bash
   ssh daniel-pi0 'sudo wg show wg0 public-key'
   ```

4. [Prove the path from outside the LAN](../edge/wireguard-private-homelab-access.md#prove-the-path-from-outside-the-lan).

To give a device a whole new config instead,
[add it](../edge/wireguard-private-homelab-access.md#add-a-device) under a new name after step 2
has installed, then [remove](../edge/wireguard-private-homelab-access.md#remove-a-device) the old
name. Land each change before you run the next command, because each command starts from the list
the Pi has installed.
