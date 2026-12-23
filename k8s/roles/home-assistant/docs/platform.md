# home-assistant — platform, auth and storage

Split out of the role's `CLAUDE.md` on 2026-08-15; the content is unchanged.
How HA itself is configured, authenticated and persisted — as opposed to what the
automations do.

## Auth, Marketplace and configuration.yaml
- **Auth: HA's own login, NOT Authelia.** `auth_exempt` on its entry is deliberate —
  Authelia forward-auth breaks the HA companion mobile app, webhooks, and long-lived
  API tokens (none can complete the portal login flow). The route still gets Traefik
  TLS + CrowdSec + per-router rate-limiting; harden the gate inside HA. If you ever want
  Authelia on the *web UI only*, you'd need per-path bypass rules for `/api/`, `/auth/`,
  and the webhook paths.
  - **`ip_ban_enabled: true` + `login_attempts_threshold: 5`** (HA's HTTP settings; see
    *HTTP settings live in HA's storage* below) auto-ban an IP after 5 failed logins
    (→ `config/ip_bans.yaml`; delete a line to unban). HA bans the client it resolves from
    X-Forwarded-For, which is the real client on both routes. On the Cloudflare-proxied route
    Traefik's `cloudflare-realip` Middleware sets XFF to CF-Connecting-IP and Traefik appends the
    Cloudflare edge, so HA receives `client, edge`. HA skips the edge only while its trusted
    proxies list the Cloudflare ranges beside the pod CIDR. Without them HA resolves the EDGE as
    the client, and a ban could lock out everyone behind that edge. Only failed PASSWORD logins
    count — tokens/app/webhooks unaffected.
    **The ban applies to every request, not just logins, and that reaches infrastructure.** HA's
    ban middleware keys on the peer address, so an unauthenticated burst from inside the cluster
    bans an INTERNAL ip. On 2026-08-23 five ad-hoc `curl` calls from daniel-box banned
    `10.42.0.1`, the node's pod-network gateway — which is also where kubelet probes come from —
    and HA then 403'd its own probes into a crash loop. The probes are immune now (they exec curl
    to `127.0.0.1`; see `k8s/roles/home-assistant/builder.py:deployment`), and monitor-bridge's HA monitor has an `ip_ban` arm
    so a ban is visible rather than silent. Note the counter has no decay: those five failures
    accumulated over 21 minutes.
  - **TOTP/MFA: enrolled (2026-06-18).** This route is internet-facing (Cloudflare-proxied
    `home-assistant.<domain>`), so MFA is the compensating control for Authelia-off; `ip_ban` is
    defense-in-depth on top. If MFA is ever reset/lost, re-enrol: HA → Profile → Multi-factor
    Authentication → TOTP (and keep the recovery code from enrolment).
- **Marketplace installs community integrations.** Home Assistant ships it built in from
  2026.11, where it replaces HACS and migrates HACS's content on the first start. Do not add
  `DOCKER_MODS=linuxserver/mods:homeassistant-hacs` back: that mod downloads `hacs.zip`
  whenever `custom_components/hacs/` is absent, with no version check, so it reinstalls the
  integration the migration removed.
  **A Marketplace integration or card lands in** `/config/custom_components/` or `/config/www/`,
  which are PVC state — the repo has no init pattern that declares one, so every such package is
  a one-time dashboard action and survives only because the Longhorn PVC does. Record any such
  install in this file. Two are installed: **Adaptive Lighting** (`adaptive_lighting`, 1.34.1),
  whose settings `configuration.yaml` declares, and **DREO** (`dreo`, 1.12.0), a UI config
  entry listed under *Integrations that exist only as UI config entries* below. The versions
  are what HA's `manifest/get` WebSocket command reported on 2026-12-09.
  **A Marketplace integration whose PyPI requirement the image lacks fails to load.** The image
  sets `UV_SYSTEM_PYTHON`, so HA installs a missing requirement into the system site-packages,
  and the root filesystem is read-only. Adaptive Lighting declares no requirement, and DREO's
  `websockets` ships in the image: the pod's log held no `Attempting install` line on
  2026-12-16. To add a package an integration needs, install it in
  `templates/Dockerfile.j2`.
- **Two files reach `/config` from Secrets, not from git.** The `config-install` init container
  installs `secrets.yaml` from the `home-assistant-secrets` Secret, which
  `templates/config/secrets.yaml.j2` renders, and `google_service_account.json` from the
  `home-assistant-google-sa` Secret, which `builder.py:google_sa_secret` writes from
  the SOPS key `google_assistant_service_account`. Both Secrets mount at `/sec` through one
  projected volume. `configuration.yaml` reads the second with `service_account: !include
  google_service_account.json`, the form HA documents, and the integration ignores the JSON's
  fields other than `client_email` and `private_key`. `project_id` comes from its own SOPS
  key, `google_assistant_project_id`, through `secrets.yaml`. The service account has a Secret
  of its own because the value is multi-line, and a Flux placeholder cannot carry a newline
  (target slice R2, PR 5). `validate_ha_config.py` loads the include as a placeholder, as it
  does a `!secret` value, because the repo holds no copy of the file.

- **`logger:` keeps two Google Cast filters while that integration is installed.** Nothing in this
  repo casts, but the integration still runs and its system user's token still works.
  - `pychromecast.controllers` is silenced at `critical` (2026-09-27, issue #2781). Its bare
    tracebacks trip the `WorkloadLogErrors` rule in
    `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`, and mask real workload failures.
  - **HA does not write the cast user's `refresh_token` anywhere (issues #3015, #8203).** A cast that
    fails logs its arguments on `homeassistant.util.logging`, and they carry that token in
    plaintext. `logger.filters` in `files/configuration.yaml` drops any record on that logger that
    matches `refresh_token` before a handler sees it. So the record reaches neither the container's
    stdout, which `kubectl logs` reads unredacted, nor `system_log` and `/api/error_log`.
    `tests/test_logger_filter_drops_refresh_token.py` applies HA's own matching rule to the shipped
    config.
  - **Two redaction layers are the backstop for a record the filter misses.** Alloy's
    `stage.replace` in `k8s/roles/loki-homelab/` strips the token on the way into Loki, and
    `redact_log_secrets` in `scripts/diagnostics/probe_lib/core.py` strips it out of `probe.py ha
    get` and `probe.py loki-query`. `probe.py loki-query --json` streams the raw body and is NOT
    redacted. To look for such a record, run `probe.py loki-query` with
    `{job="k8s", container="home-assistant"} |= "_handle_signal_show_view"`.
- **`configuration.yaml` ships verbatim** from `files/configuration.yaml` — the ConfigMap
  (`k8s/roles/home-assistant/`) carries it with `lookup('file')`, and an init container
  installs it into `/config` at pod start. The manifests task rollout-restarts HA when the rendered config changes,
  so an edit takes effect on the next deploy. **Note:** HA may rewrite parts of its
  own config via the UI, but this file is the source of truth and is
  overwritten on deploy — keep UI-managed config (integrations, etc.) in the areas HA
  stores separately (`.storage/`, the recorder DB…), which are NOT templated.
- **HTTP settings live in HA's storage, not in `configuration.yaml`.** HA migrated the
  `http:` block into its own store (Settings > System > Network) on 2026-09-24 and ignores the
  YAML from then on, so the block is gone from `files/configuration.yaml`. Git no longer
  holds these values; HA's backup of the `home-assistant-config` claim does. The store must hold:
  - `use_x_forwarded_for: true`, so HA honors Traefik's `X-Forwarded-For`. HA refuses a
    forwarded request from an untrusted peer with "400 Bad Request".
  - `trusted_proxies`: the pod CIDR (`k3s_pod_cidr` in `k8s/vars.yml`, `10.42.0.0/16`) plus
    every range in `cloudflare_ips` (`estate/vars.yml`). HA reads XFF only from a trusted peer,
    then walks it right-to-left and takes the first entry it does not trust, so the list holds
    every address that can appear to the RIGHT of the client. In-cluster callers
    (monitor-bridge, homelab-mcp) and the exec probes send no XFF, so HA uses their peer
    address. A WireGuard peer arrives as the Pi's LAN address, because the Pi's VPN masquerades.
  - `ip_ban_enabled: true`, `login_attempts_threshold: 5`.

  DECIDED: the whole pod CIDR, not Traefik's pod IP. Traefik's connection to HA is pod-to-pod,
  never SNAT'd to a node address, and its pod IP changes on every restart. The cost: a pod the
  HA NetworkPolicy admits on 8123 could forge XFF to dodge `ip_ban` or misattribute a log line.
  It cannot bypass auth, because there is no `trusted_networks` auth provider.

  To read the live values, send the admin-only WebSocket command `http/config` and read its
  `stable` slot. To change them, use the Network page, or send `http/config/configure` with the
  whole config. HA stores it as `pending`, restarts, and reverts to `stable` after 5 minutes
  unless `http/config/promote` confirms it. When `cloudflare_ips` changes, update this list
  the same way. monitor-bridge's `ha_trusted_proxies` row reads the `stable` slot every cycle
  and pages `HomeAssistantTrustedProxiesDrifted` when the list differs from the pod CIDR plus
  `cloudflare_ips`, or when either flag is off. The command is admin-only, so
  `monitor_bridge_ha_token` must belong to an admin user.
  - **Smart-plug entity_id renames (2026-06-25, NOT templated — survives deploy, NOT a Z2M re-pair).**
    The 3 room plugs paired with raw Z2M IEEE entity_ids (e.g. `switch.0xffffb40e06088788`); renamed
    in the **HA entity registry** to `switch.air_purifier` / `switch.airgradient_lamp` /
    `switch.behind_bed` (+ all their sub-entities `<domain>.<slug>_<suffix>`). Entity-id renames are
    **WebSocket-only** (`config/entity_registry/update` with `new_entity_id`) — the REST API / probe
    can't. The registry lives in `.storage`, so this persists across deploys but a **Zigbee re-pair
    re-mints the IEEE ids** → re-apply (the one-off WS loop reuses `probe.py`'s token/IP/WS helpers).
    `switch.desk_surge_protector_strip` already had a clean id. `automation.bedroom_air_purifier_presence`
    references the renamed `switch.air_purifier`.

### Rotating the cast user's refresh token

To void the token, delete the Google Cast integration: Settings → Devices & services → Google
Cast → ⋮ → Delete. Do not add it again, because nothing here uses it.

The token is not in SOPS. HA's cast integration creates a system user for the config entry and
mints the token itself (`homeassistant/components/cast/home_assistant_cast.py`,
`async_setup_ha_cast`). The token is a working HA API credential until the entry is deleted.
Removing the entry deletes the system user, and its token with it (`async_remove_entry` calls
`async_remove_user`). HA refuses to delete a system user from Settings → People.

## Integrations that exist only as UI config entries

These integrations accept no YAML setup, so HA keeps them as config entries in
`/config/.storage/core.config_entries` on the PVC. A rebuild without the PVC re-adds each one
in Settings → Devices & services → Add integration, with the settings below. Each was read
from `GET /api/config/config_entries/entry` on 2026-12-09. No credential is recorded here.

- **MQTT** (`mqtt`): broker `mosquitto`, port 1883, the in-namespace Service of the
  `mosquitto` role. It authenticates as the broker's single user, the SOPS keys
  `mqtt_username` and `mqtt_password`. Every Zigbee2MQTT entity arrives through it by MQTT
  discovery.
- **Network UPS Tools** (`nut`): host `nut.homelab.svc.cluster.local`, port 3493, the
  Service of the `nut` role.
- **Google Cast** (`cast`): do not re-add it. Nothing here uses it, and *Rotating the cast
  user's refresh token* above says how to delete it.
- **DREO** (`dreo`, Marketplace): the operator's Dreo cloud account login. It provides
  `fan.tower_fan`.
- **AirGradient** (`airgradient`): the local AirGradient ONE, device name `I-9PSL`. The
  repo does not hold its LAN address; read it from the entry's device page before a rebuild.
  Pod networking has no mDNS, so the entry takes an address, not a discovered name.
- **Met.no** (`met`): the entry `Home`, created at onboarding, which follows the home zone's
  location and takes no other setting.

**The bedroom Nest Hub Max stays plugged in at its reserved address, `10.0.0.136`**, because
`hosts/components/pi-power-wake` reads it as the sign that mains power is back.

## Storage and networking
- **All persistent state is the `home-assistant-config` Longhorn PVC → `/config`** (`longhorn`
  class → daily R2 backup, ADR 0007; Kopia stopped covering this at the cutover): the SQLite
  recorder DB, `.storage/`, secrets, automations, and the templated `configuration.yaml`.
  That Longhorn backup is the only one: HA's own automatic backup stays off, by the
  operator's ruling of 2026-12-09.
- **Each deploy kills the old pod, and HA can come back with old states.** The start log then has
  "could not validate that the sqlite3 database was shutdown cleanly". SQLite recovers the recorder
  from its WAL. The helpers do not recover: HA saves them every 15 minutes, so sleep mode or a fan
  speed set by hand can return up to 15 minutes old.
  - **Measured.** All 7 starts in the day before 2026-12-23 logged that line. HA ran on for the
    whole 30-second grace after the stop request, and one old pod still ran automations 14 seconds
    after it. Under Docker on 2026-06-18, a timed `docker stop` ended in a kill (exit 137) at both a
    30-second and a 90-second grace. So a longer `terminationGracePeriodSeconds` only slows every
    rollout.
  - **Inferred.** s6 runs as root and HA runs as `puid`, and without the `KILL` capability root
    cannot signal another user's process. The container dropped `KILL` in every measurement above,
    the Docker one included. Nobody has seen the refusal in this container. Pi-hole lacks `KILL`
    too, and its log shows `Operation not permitted`.
  - **Not yet known.** `builder.py:deployment` adds `KILL` (operator, 2026-12-23), and the second
    restart after that deploy decides it. The first restart still stops a pod that has no `KILL`. If
    the second start logs the line again, reopen #13209 with the log lines.
- **Pod networking, not host** (was bridge networking under Docker — same consequence). Cloud/
  API-based integrations work fine. **Local device discovery** (mDNS/SSDP, Bluetooth, Zigbee/Z-Wave
  USB dongles) generally needs host networking and/or device passthrough — which is incompatible
  with the ingress-routed setup here. It has never been needed: the Zigbee coordinator is
  network-attached (SLZB-06M over TCP), which is also what let the whole smart-home stack move
  hosts at slice 5. Revisit only if you add local hardware. `configuration.yaml` therefore
  lists `default_config`'s integrations explicitly and leaves out bluetooth, dhcp, ssdp, usb
  and zeroconf. `tests/test_configuration_lists_default_config.py` fails on each HA bump
  until someone re-derives the list from the new version's manifest.

## Slow rollouts come from the image pull, not the volume

A cold pull of the Home Assistant image caused the October 2026 rollout outages (#4188). The
Deployment is `Recreate`, so the old pod stopped before the new pod's pull began, and HA was
down for the whole pull.

- **The 2026.10.0 bump, 2026-10-10.** HA was down for about 28 minutes. Loki holds
  `NodePublishVolume` lines at 04:02:41Z and 04:15:42Z, one for each pod that waited. Both of
  those pods unpublished at 04:30:12Z, and the pod that started at 04:30:13Z served.
- **The 2026.10.2 bump, 2026-10-17.** The main container read `PodInitializing` from 06:25Z to
  06:49:30Z. daniel-box received 722 MB more than in the preceding 26 minutes, which is the
  720 MB image at about 0.46 MB/s.
- **The longer part of that outage was the rollback, in a path HA no longer takes.** The stuck
  pods held the volume until 06:50Z, so `k8s/volume-revert` timed out on its detach wait. It
  had already scaled the Deployment to zero, and HA stayed at zero until 11:57Z. Flux owns this
  role, so no automated rollback runs here.
- **The volume was not the cause.** `config-install` writes to the volume, and it read
  `Completed` in both stuck pods on 2026-10-17. Longhorn logged no detach during either wait.

The `home-assistant-prepull` Kustomization moves the pull ahead of the restart. Rollouts with it
were down for about 2 minutes on 2026-10-25 and 2026-10-27, but neither was a large pull. On
2026-10-25 the Job lasted under 2 minutes and daniel-box received about 8 MB more than the
baseline. The 2026-10-27 rollout changed only the init image.

To read a large pull after its Pod events expire, use Prometheus:

- **The pull's length:** `kube_job_status_active{job_name=~"prepull-home-assistant-.*"}`.
- **The outage's length:** `probe_success{instance=~".*home-assistant.*"}`.
- **A pull that the pre-pull missed:** `kube_pod_container_status_waiting_reason` reads
  `PodInitializing` on the main container while
  `kube_pod_init_container_status_terminated_reason` reads `Completed`. A pod with init
  containers reports that reason during the main container's pull.

Read them within 30 days of the rollout, which is Prometheus' retention time
(`k8s/roles/observability/defaults/main.yml:observability_prometheus_retention`). Its size cap can
end the window sooner.

## The container runs on a read-only root

- **The home-assistant container runs with `readOnlyRootFilesystem: true`.** The LSIO init
  detects the read-only root (`S6_READ_ONLY_ROOT=1`) and skips its writes outside `/config`,
  `/run` and `/tmp`. `/run` is a Memory emptyDir and `/tmp` a disk emptyDir. Any other path a
  new tool writes needs its own emptyDir.
- **The image does the init's three root writes at build time.**
  `k8s/roles/home-assistant/templates/Dockerfile.j2` renames the Python tree from
  `/usr/local/lib/python3.X.bak` into place, sets abc to the estate's `puid` and `pgid`, and
  adds abc to `lsio`. The init skips each one because its own guard already holds. Changing
  `puid` or `pgid` in the estate takes an image rebuild.
- **`config-install` runs as `puid`/`pgid`, the uid baked into abc.** The init re-owns
  `/config` to abc on every start, so a mismatch hands the claim to the wrong uid.
  `tests/services/apps/test_home_assistant_runs_read_only.py` holds the image and the init
  container to the estate.
- **The rename doubles the pull.** An image layer cannot record a rename, so the rename
  layer stores the whole Python tree a second time, and a full pull measured 1379.7 MB.
  Seeding the tree into an emptyDir instead would copy it on every start.
  Flattening the build into one layer was declined; the `DECIDED` note above the
  Dockerfile's `RUN` gives the measured trade-off.
- **The image's `setcap` on the Python binary fails**, as it did on the writable root: the
  container lacks `CAP_SETFCAP`, and HA binds 8123, so it needs no capability.

## How the role deploys: built image, Flux apply, pre-apply snapshot, port 8123 without Authelia

- **Built from a pinned LSIO base, Renovate-managed**, NOT `:latest`. HA is stateful with
  monthly, occasionally-breaking releases, so it belongs in the critical/stateful tier (like
  jellyfin and the *arr stack). promote's `images` job builds `templates/Dockerfile.j2` and
  pushes it to GHCR under a content tag. Renovate's dockerfile manager tracks the `FROM` tag
  through the `/linuxserver/` regex.
- **This role is both the workload and the config-authoring home** — validate-ha-config, the
  macro tests, `sanctioned_writers.yml` and the skills all anchor here, and its ConfigMap
  ships `files/` into the cluster. Edit HA config in the role, then merge; `promote` applies it.
- **Flux applies it.** Its `containers_list` entry
  is in `k8s/services.yml`, so nothing applies it by hand, and a
  merged change reaches the cluster when `promote` publishes and verifies the next bundle. The
  Deployment is `Recreate`, so a
  change that rolls it takes HA down for the length of the pod restart, about 2 minutes. The
  `home-assistant-prepull` Kustomization pulls the image, about 1.38 GB, onto the node before that
  restart, so the old pod serves through the pull (`flux_prepull_timeout` in
  `defaults/main.yml`, #5855). `docs/platform.md` has the outages a cold pull caused (#4188).
- **The `home-assistant-snapshot` Job snapshots `home-assistant-config` before each revision
  applies**. The home-assistant Kustomization depends on `home-assistant-snapshot`, so
  a revision applies only after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the
  Job's checks. A failed revision that changes home-assistant writes the stateful hold, and
  `promote` does not reset `prod`, because the failed image may already have migrated the
  config volume. Nothing reverts the claim on its own: the operator follows the revert
  runbook in `docs/recovery/drills/volume-snapshot-drills.md`. A revert invalidates a companion-app token minted
  after the snapshot, which forces that device to re-authenticate. No Renovate rule automerges
  a dockerfile-manager bump, so the base bump waits for a landing. `k8s_autodeploy: true` keeps
  the role off the denylist, so the Renovate agent's lander may land it.
- **The Google project id in `secrets.yaml` and the Google service-account Secret substitute from
  `homelab-cluster-vars`.** Their values are `${<key>}` placeholders in the published
  render, and Flux substitutes the values from the `homelab-cluster-vars` Secret. A rotation
  reaches the cluster only through `cluster_vars.py write`.
- **Its snapshot and rollout.** The `home-assistant-snapshot` Job takes the pre-apply
  snapshot, and the Kustomization's `wait` holds the rollout.
- **Port 8123, no Authelia**, so the companion app works unchanged. MQTT goes via the
  in-cluster `mosquitto` Service, NUT via the in-cluster `nut` Service (admitted by
  `k8s/roles/netpol-baseline/builder.py:nut`).
- **Pinned to `k8s_primary_node`** with the home-critical chain, beside mosquitto and the
  VIPs (#3452):
  `k8s/roles/home-assistant/builder.py:DECIDED: every Deployment of a home-critical`.
