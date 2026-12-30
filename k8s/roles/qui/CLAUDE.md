# qui — a second web UI for qBittorrent, with automations, backups and cross-seed

qui manages the cluster's qBittorrent through qBittorrent's own WebUI API. qBittorrent's
WebUI stays in place as the fallback.

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=qui` gates the rollout
- **Image:** `ghcr.io/autobrr/qui` (`qui_k8s_image`)
- **Route:** `qui.<domain>` · `qui.local.<domain>`, Authelia one_factor
- **Claim:** `qui-config` (weekly -> B2 (default target))
<!-- /generated_from -->

## Notable

- **qui keeps its own login behind Authelia.** qui's auth-disabled
  mode trusts every address in `QUI__AUTH_DISABLED_ALLOWED_CIDRS`. Traefik's pod address
  changes on every reschedule, so that list would have to be the whole pod CIDR. Every pod in
  the cluster could then drive qBittorrent through qui. Upstream also asks the operator, not
  a tool, to set the acknowledgement variable that mode needs
  (`k8s/roles/qui/builder.py:DECIDED: qui keeps its own login`).
- **qui's login page offers OIDC through Authelia, on the LAN name only.** The Authelia client
  `qui` registers one callback, on `qui.local.<domain>`, and qui's issuer is the LAN portal,
  because Authelia derives its issuer from the request host. On `qui.<domain>` the password
  form is the way in, and it stays on as the break-glass path during an Authelia outage. The
  client's `qui` authorization policy admits the operator alone, because qui holds one user
  account. The client secret is one credential in two SOPS keys, `qui_oidc_client_secret` and
  the digest `qui_oidc_client_secret_hash`, so rotate them together, as
  *OIDC client secrets* in `docs/deploy/secret-rotation.md` describes.
  `tests/services/authelia/test_authelia_qui_client.py` holds the two roles to the settings
  each writes.
- **The qBittorrent instance is live state in `qui.db`, not in this role.** The operator adds
  it once in qui's UI, with the URL `http://qbittorrent:8080` and qBittorrent's existing
  WebUI login. qui encrypts that password with the session secret in its `config.toml` on
  `qui-config`, which qui writes on its first start, so a restore of the claim brings both
  back together. qBittorrent locks its WebUI after 5 failed logins
  (`k8s/roles/qbittorrent/CLAUDE.md`, *Don't debug a login by retrying it*), so check the password before you
  save the instance.
- **qui reaches another service only when that service's fence and qui's own outbound policy both
  list it.** `qui` is in the `netpol_from` of the qbittorrent, sonarr, radarr and prowlarr
  entries in `k8s/services.yml`, and `k8s/roles/qui/builder.py:CONNECTED_APPS` names the same
  four. Without either, the call fails while qui's pod reads Ready. A new integration, such as
  Lidarr, needs both.
- **The `qui-egress` policy also admits the `.local.` routes, for the OIDC sign-in, DNS and the
  internet, and no other private address**
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
- **qui has no VPN tunnel, so its traffic leaves from the home address.** The Deployment
  turns off tracker icon fetching for that reason. Cross-seed sends searches to Torznab
  indexers, so point it at Prowlarr inside the cluster (`http://prowlarr:9696`).
- **qui's backups cover what a `qbittorrent-config` revert cannot.** qui writes snapshots of
  torrent state and the `.torrent` files under `backups/` on `qui-config`. That claim's weekly
  B2 backup shares Thursday's shard with `qbittorrent-config`.
- **`GOMEMLIMIT` follows the memory limit.** The builder derives it from
  `k8s/roles/qui/defaults/main.yml:qui_k8s_mem_limit_mib` by upstream's rule: the limit less
  10%, or less 64 MiB when 10% is smaller. qui's memory grows with the torrent count, so when
  it OOMs, raise that one value.
- **qui is the cluster's only source of qBittorrent metrics.** It serves Prometheus metrics
  on port 9074 at `/metrics`, scraped as job `qui`: qBittorrent instance and transfer stats,
  tracker status, cross-seed match counts and qui's own process stats. The port is the
  `metrics` item on qui's entry in `k8s/services.yml`, and the Deployment passes it to qui as
  `QUI__METRICS_PORT`. The Service's `metrics` port in `service_extra_ports` is a second copy
  of it, so change the two together. No test compares them: a Service port that differs shows
  as `ScrapeTargetDown`.
  The endpoint has no basic auth, because qui takes only plaintext credentials; the homelab
  baseline NetworkPolicy admits Prometheus, Traefik and the nodes, and no route reaches the
  port (`k8s/roles/qui/builder.py:DECIDED: no basic auth on the metrics port`).
- **The image pin is the version.** The Deployment turns off qui's update check and
  self-update, so Renovate's bump is the only upgrade path.

## Editing

- Manifests: `k8s/roles/qui/builder.py`. Its Service and IngressRoute come from
  `scripts/renderer/builders/edge.py:default_service` and
  `scripts/renderer/builders/edge.py:default_ingressroutes`, off the containers_list entry.
- Image pin, Renovate stance, resources and uid: `defaults/main.yml`.
