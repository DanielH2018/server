---
generated_from: scripts/docs/service_catalog.py
generated_at: 2026-12-31 01:27 UTC
generated_sha: ce19b0b5e4
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/service_catalog.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# All Services

75 service(s), each a k3s role that Flux applies, through `promote`, after its change merges. The Node column says where its pods can run. `pinned` names the only node they schedule on, so they stop when it goes down. `prefers` names the node the scheduler tries first. A pod that moved to another node stays there until it is recreated. `free` lets the scheduler pick. A role with no pods in its render configures something installed elsewhere, or routes to a backend outside the cluster.

| Service | Node | Route | Auth | Backup tier |
|---|---|---|---|---|
| airflow | prefers daniel-server | <span class="fqdn" data-host="airflow">airflow.&lt;domain&gt;</span> · <span class="fqdn" data-host="airflow.local">airflow.local.&lt;domain&gt;</span> | Authelia two_factor | daily -> R2 |
| artifacts | pinned daniel-box | <span class="fqdn" data-host="artifacts">artifacts.&lt;domain&gt;</span> · <span class="fqdn" data-host="artifacts.local">artifacts.local.&lt;domain&gt;</span> | Authelia one_factor | no PVC (stateless) |
| authelia | pinned daniel-box | <span class="fqdn" data-host="auth">auth.&lt;domain&gt;</span> · <span class="fqdn" data-host="auth.local">auth.local.&lt;domain&gt;</span> | no Authelia: the SSO portal itself, which cannot sit behind its own forward-auth | daily -> R2; no backup (StorageClass longhorn-nobackup) |
| autofix-bridge | pinned daniel-box | no route (infra role) | none (no route) | no PVC (stateless) |
| bento-pdf | prefers daniel-server | <span class="fqdn" data-host="bento-pdf.local">bento-pdf.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no PVC (stateless) |
| blackbox-exporter | free | no route (infra role) | none (no route) | no PVC (stateless) |
| cloudflare-ddns | prefers daniel-server | no route (infra role) | none (no route) | no PVC (stateless) |
| cluster-base | no pods in its render | no route (infra role) | none (no route) | no PVC (stateless) |
| code-server | pinned daniel-box | <span class="fqdn" data-host="code-server">code-server.&lt;domain&gt;</span> · <span class="fqdn" data-host="code-server.local">code-server.local.&lt;domain&gt;</span> | Authelia two_factor | no backup (listed in k3s_longhorn_nobackup_volumes); weekly -> B2 (default target) |
| configarr | free | no route (infra role) | none (no route) | no PVC (stateless) |
| coredns | free | no route (infra role) | none (no route) | no PVC (stateless) |
| crowdsec | pinned daniel-box | no route (infra role) | none (no route) | no backup (listed in k3s_longhorn_nobackup_volumes) |
| deploy-ui | no pods in its render | <span class="fqdn" data-host="deploy">deploy.&lt;domain&gt;</span> · <span class="fqdn" data-host="deploy.local">deploy.local.&lt;domain&gt;</span> | Authelia two_factor | no PVC (stateless) |
| docs | pinned daniel-box | <span class="fqdn" data-host="docs">docs.&lt;domain&gt;</span> · <span class="fqdn" data-host="docs.local">docs.local.&lt;domain&gt;</span> | Authelia one_factor | no PVC (stateless) |
| dri-device-plugin | pinned daniel-box | no route (infra role) | none (no route) | no PVC (stateless) |
| failed-pod-reaper | free | no route (infra role) | none (no route) | no PVC (stateless) |
| flux | free | no route (infra role) | none (no route) | no PVC (stateless) |
| freshrss | prefers daniel-server | <span class="fqdn" data-host="freshrss">freshrss.&lt;domain&gt;</span> · <span class="fqdn" data-host="freshrss.local">freshrss.local.&lt;domain&gt;</span> | Authelia one_factor | weekly -> B2 (default target) |
| game-stats | prefers daniel-server | no route (infra role) | none (no route) | weekly -> B2 (default target) |
| headlamp | prefers daniel-server | <span class="fqdn" data-host="headlamp">headlamp.&lt;domain&gt;</span> · <span class="fqdn" data-host="headlamp.local">headlamp.local.&lt;domain&gt;</span> | Authelia one_factor | no PVC (stateless) |
| home-assistant | pinned daniel-box | <span class="fqdn" data-host="home-assistant">home-assistant.&lt;domain&gt;</span> · <span class="fqdn" data-host="home-assistant.local">home-assistant.local.&lt;domain&gt;</span> | no Authelia: forward-auth breaks the companion app; HA's login and TOTP gate | daily -> R2 |
| homelab-mcp | pinned daniel-box | `mcp.local.<domain>` (no browser page, LAN only) | no Authelia | no PVC (stateless) |
| homepage | prefers daniel-server or daniel-pi5 | <span class="fqdn" data-host="homepage">homepage.&lt;domain&gt;</span> · <span class="fqdn" data-host="homepage.local">homepage.local.&lt;domain&gt;</span> | Authelia one_factor | no PVC (stateless) |
| ical-proxy | prefers daniel-server | no route (infra role) | none (no route) | no PVC (stateless) |
| jellyfin | pinned daniel-box | <span class="fqdn" data-host="jellyfin">jellyfin.&lt;domain&gt;</span> · <span class="fqdn" data-host="jellyfin.local">jellyfin.local.&lt;domain&gt;</span> | no Authelia: TV and phone apps cannot complete a web SSO flow | weekly -> B2 (default target); not Longhorn (media-local) |
| jupyterlab | prefers daniel-server | <span class="fqdn" data-host="jupyter.local">jupyter.local.&lt;domain&gt;</span> (LAN only) | Authelia two_factor | weekly -> B2 (default target) |
| k3s-pi | no pods in its render | no route (infra role) | none (no route) | no PVC (stateless) |
| karakeep | free: karakeep-archive-pruner; prefers daniel-server: karakeep-chrome, karakeep-meilisearch, karakeep-time-tagger, karakeep | <span class="fqdn" data-host="karakeep">karakeep.&lt;domain&gt;</span> · <span class="fqdn" data-host="karakeep.local">karakeep.local.&lt;domain&gt;</span> | Authelia one_factor, not on public /api/trpc/, /api/assets, /api/health | no backup (StorageClass longhorn-nobackup); weekly -> B2 (default target) |
| karma | free | <span class="fqdn" data-host="karma">karma.&lt;domain&gt;</span> · <span class="fqdn" data-host="karma.local">karma.local.&lt;domain&gt;</span> | Authelia two_factor | no PVC (stateless) |
| lidarr | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="lidarr">lidarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="lidarr.local">lidarr.local.&lt;domain&gt;</span> | Authelia one_factor | no backup (listed in k3s_longhorn_nobackup_volumes); not Longhorn (media-local); weekly -> B2 (default target) |
| littlelink | prefers daniel-server | <span class="fqdn" data-host="www">www.&lt;domain&gt;</span> · <span class="fqdn" data-host="www.local">www.local.&lt;domain&gt;</span> | no Authelia: the public landing page | no PVC (stateless) |
| livesync | prefers daniel-server | `livesync.<domain>` · `livesync.local.<domain>` (no browser page) | no Authelia: clients send a sync token and basic auth and cannot pass 2FA; traefik's livesync-gate-secret routes them | weekly -> B2 (default target) |
| loki-homelab | every untainted node: alloy; prefers daniel-server: loki-homelab | `loki-homelab.local.<domain>` (no browser page, LAN only) | no Authelia: its only routes are ClientIP-confined doors for probe.py on the nodes and the Pi's push; a LogQL client cannot follow an Authelia redirect | no backup (StorageClass longhorn-nobackup) |
| longhorn | every untainted node: longhorn-manager; free: longhorn-driver-deployer, longhorn-global-manager, longhorn-ui | no route (infra role) | none (no route) | no PVC (stateless) |
| longhorn-backup | no pods in its render | no route (infra role) | none (no route) | no PVC (stateless) |
| longhorn-reconcile | free | no route (infra role) | none (no route) | no PVC (stateless) |
| longhorn-restore-drill | free | no route (infra role) | none (no route) | no declared tier (runtime claim named by a shell variable) |
| longhorn-seed | free | no route (infra role) | none (no route) | no PVC (stateless) |
| longhorn-ui | no pods in its render | <span class="fqdn" data-host="longhorn.local">longhorn.local.&lt;domain&gt;</span> (LAN only) | Authelia two_factor | no PVC (stateless) |
| maintainerr | prefers daniel-server | <span class="fqdn" data-host="maintainerr">maintainerr.&lt;domain&gt;</span> · <span class="fqdn" data-host="maintainerr.local">maintainerr.local.&lt;domain&gt;</span> | Authelia two_factor | weekly -> B2 (default target) |
| media-volume | no pods in its render | no route (infra role) | none (no route) | not Longhorn (media-local) |
| metallb | free: controller; every untainted node: speaker | no route (infra role) | none (no route) | no PVC (stateless) |
| monitor-bridge | pinned daniel-box | no route (infra role) | none (no route) | no PVC (stateless) |
| mosquitto | pinned daniel-box | no route (infra role) | none (no route) | no backup (StorageClass longhorn-nobackup) |
| n8n | free: n8n-export; prefers daniel-box: n8n-runners, n8n | <span class="fqdn" data-host="n8n">n8n.&lt;domain&gt;</span> · <span class="fqdn" data-host="n8n.local">n8n.local.&lt;domain&gt;</span> | Authelia two_factor | weekly -> B2 (default target); daily -> R2 |
| navidrome | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="navidrome">navidrome.&lt;domain&gt;</span> · <span class="fqdn" data-host="navidrome.local">navidrome.local.&lt;domain&gt;</span> | Authelia one_factor, not on public /rest/ | weekly -> B2 (default target); not Longhorn (media-local) |
| netpol-baseline | no pods in its render | no route (infra role) | none (no route) | no PVC (stateless) |
| node-exporter | every untainted node | no route (infra role) | none (no route) | no PVC (stateless) |
| nut | pinned daniel-server | no route (infra role) | none (no route) | no PVC (stateless) |
| nut-exporter | prefers daniel-server | no route (infra role) | none (no route) | no PVC (stateless) |
| observability | pinned daniel-box: alertmanager, kube-state-metrics, prometheus; every untainted node: otel-collector; prefers daniel-box: grafana; free: loki, tempo | <span class="fqdn" data-host="grafana">grafana.&lt;domain&gt;</span> · <span class="fqdn" data-host="grafana.local">grafana.local.&lt;domain&gt;</span> | Authelia one_factor | no backup (StorageClass longhorn-nobackup) |
| peanut | prefers daniel-server | <span class="fqdn" data-host="peanut.local">peanut.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no PVC (stateless) |
| pihole | pinned daniel-box | <span class="fqdn" data-host="pihole.local">pihole.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no backup (StorageClass longhorn-nobackup) |
| pihole-exporter | prefers daniel-server | no route (infra role) | none (no route) | no PVC (stateless) |
| prowlarr | free: prowlarr-app-keys; prefers daniel-server: prowlarr, flaresolverr | <span class="fqdn" data-host="prowlarr.local">prowlarr.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | weekly -> B2 (default target) |
| qbittorrent | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="qbittorrent.local">qbittorrent.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | weekly -> B2 (default target); not Longhorn (media-local); no backup (StorageClass longhorn-nobackup) |
| qui | prefers daniel-server | <span class="fqdn" data-host="qui">qui.&lt;domain&gt;</span> · <span class="fqdn" data-host="qui.local">qui.local.&lt;domain&gt;</span> | Authelia one_factor | weekly -> B2 (default target) |
| radarr | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="radarr">radarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="radarr.local">radarr.local.&lt;domain&gt;</span> | Authelia one_factor | weekly -> B2 (default target); not Longhorn (media-local) |
| slskd | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="slskd.local">slskd.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no backup (StorageClass longhorn-nobackup); not Longhorn (media-local) |
| smartctl-exporter | every untainted node | no route (infra role) | none (no route) | no PVC (stateless) |
| sonarr | pinned daniel-box (local PV media-data) | <span class="fqdn" data-host="sonarr">sonarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="sonarr.local">sonarr.local.&lt;domain&gt;</span> | Authelia one_factor | weekly -> B2 (default target); not Longhorn (media-local) |
| speedtest | prefers daniel-server | <span class="fqdn" data-host="speedtest.local">speedtest.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no backup (StorageClass longhorn-nobackup) |
| sports-db | prefers daniel-server | no route (infra role) | none (no route) | no backup (listed in k3s_longhorn_nobackup_volumes) |
| system-upgrade | unknown (required node affinity not on kubernetes.io/hostname) | no route (infra role) | none (no route) | no PVC (stateless) |
| texbrain | prefers daniel-server | <span class="fqdn" data-host="texbrain.local">texbrain.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no PVC (stateless) |
| tft-assistant | pinned daniel-server | <span class="fqdn" data-host="tft">tft.&lt;domain&gt;</span> · <span class="fqdn" data-host="tft.local">tft.local.&lt;domain&gt;</span> | Authelia one_factor | no backup (StorageClass longhorn-nobackup); weekly -> B2 (default target) |
| tft-dev | no pods in its render | <span class="fqdn" data-host="tft-dev.local">tft-dev.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | no PVC (stateless) |
| traefik | pinned daniel-box | no route (infra role) | none (no route) | daily -> R2 |
| traefik-crds | no pods in its render | no route (infra role) | none (no route) | no PVC (stateless) |
| valheim | pinned daniel-box | no route (infra role) | none (no route) | weekly -> B2 (default target); no backup (StorageClass longhorn-nobackup) |
| vault-mcp | free | `vault-mcp.<domain>` · `vault-mcp.local.<domain>` (no browser page) | no Authelia: claude.ai's connector cannot pass forward-auth; the app checks Authelia's OAuth tokens | no backup (StorageClass longhorn-nobackup) |
| vaultwarden | no pods in its render | no route (infra role) | none (no route) | daily -> R2 |
| wg-easy | pinned daniel-box | <span class="fqdn" data-host="wg-easy.local">wg-easy.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | weekly -> B2 (default target) |
| zigbee2mqtt | pinned daniel-box | <span class="fqdn" data-host="zigbee2mqtt.local">zigbee2mqtt.local.&lt;domain&gt;</span> (LAN only) | Authelia one_factor | daily -> R2 |
| zot | pinned daniel-box: zot; free: zot-tagger | no route (infra role) | none (no route) | no backup (StorageClass longhorn-nobackup) |

## Underivable facts

1 field(s) read `unknown`. A fact with no machine-readable source prints its reason rather than a guess — see the FIELD NOTES section of `scripts/docs/service_catalog.py` for which facts those are and why.
