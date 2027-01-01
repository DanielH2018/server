---
generated_from: scripts/docs/reference/networking.py
generated_at: 2027-01-01 16:15 UTC
generated_sha: 167fafb666
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/networking.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Networking

The route each service answers on, where it is reachable from, and the middlewares in front of it.

## Routes

40 routed k8s service(s).

!!! note "The domain is filled in by your browser"
    A route answers on the LAN name, the public name or both, and a static page cannot know which one you are on, so the generator writes `<domain>`. On the docs site the routes below become links, built from the domain of the URL you are reading this on — so you get LAN links on the LAN name and public links on the public one.


15 route(s) are LAN-only, and the rest answer on both names. The absent Host rule is what keeps a LAN-only route off the internet, not DNS — the Cloudflare wildcard resolves any name.

| Service | Route | Reachable from | Middlewares |
|---|---|---|---|
| airflow | <span class="fqdn" data-host="airflow">airflow.&lt;domain&gt;</span> · <span class="fqdn" data-host="airflow.local">airflow.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| artifacts | <span class="fqdn" data-host="artifacts">artifacts.&lt;domain&gt;</span> · <span class="fqdn" data-host="artifacts.local">artifacts.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| authelia | <span class="fqdn" data-host="auth">auth.&lt;domain&gt;</span> · <span class="fqdn" data-host="auth.local">auth.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| bento-pdf | <span class="fqdn" data-host="bento-pdf.local">bento-pdf.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| code-server | <span class="fqdn" data-host="code-server">code-server.&lt;domain&gt;</span> · <span class="fqdn" data-host="code-server.local">code-server.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| deploy-ui | <span class="fqdn" data-host="deploy">deploy.&lt;domain&gt;</span> · <span class="fqdn" data-host="deploy.local">deploy.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia`, `deploy-ui-key@file` |
| docs | <span class="fqdn" data-host="docs">docs.&lt;domain&gt;</span> · <span class="fqdn" data-host="docs.local">docs.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| freshrss | <span class="fqdn" data-host="freshrss">freshrss.&lt;domain&gt;</span> · <span class="fqdn" data-host="freshrss.local">freshrss.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| headlamp | <span class="fqdn" data-host="headlamp">headlamp.&lt;domain&gt;</span> · <span class="fqdn" data-host="headlamp.local">headlamp.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| home-assistant | <span class="fqdn" data-host="home-assistant">home-assistant.&lt;domain&gt;</span> · <span class="fqdn" data-host="home-assistant.local">home-assistant.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| homelab-mcp | `mcp.local.<domain>` (no browser page, LAN only) | LAN only | `rate-limit` |
| homepage | <span class="fqdn" data-host="homepage">homepage.&lt;domain&gt;</span> · <span class="fqdn" data-host="homepage.local">homepage.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| jellyfin | <span class="fqdn" data-host="jellyfin">jellyfin.&lt;domain&gt;</span> · <span class="fqdn" data-host="jellyfin.local">jellyfin.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| jupyterlab | <span class="fqdn" data-host="jupyter.local">jupyter.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| karakeep | <span class="fqdn" data-host="karakeep">karakeep.&lt;domain&gt;</span> · <span class="fqdn" data-host="karakeep.local">karakeep.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` (not on public `/api/trpc/`, `/api/assets`, `/api/health`), `csp-karakeep` |
| karma | <span class="fqdn" data-host="karma">karma.&lt;domain&gt;</span> · <span class="fqdn" data-host="karma.local">karma.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| lidarr | <span class="fqdn" data-host="lidarr">lidarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="lidarr.local">lidarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| littlelink | <span class="fqdn" data-host="www">www.&lt;domain&gt;</span> · <span class="fqdn" data-host="www.local">www.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| livesync | `livesync.<domain>` · `livesync.local.<domain>` (no browser page) | LAN + public | `rate-limit` |
| loki-homelab | `loki-homelab.local.<domain>` (no browser page, LAN only) | LAN only | `rate-limit` |
| longhorn-ui | <span class="fqdn" data-host="longhorn.local">longhorn.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| maintainerr | <span class="fqdn" data-host="maintainerr">maintainerr.&lt;domain&gt;</span> · <span class="fqdn" data-host="maintainerr.local">maintainerr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| n8n | <span class="fqdn" data-host="n8n">n8n.&lt;domain&gt;</span> · <span class="fqdn" data-host="n8n.local">n8n.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| navidrome | <span class="fqdn" data-host="navidrome">navidrome.&lt;domain&gt;</span> · <span class="fqdn" data-host="navidrome.local">navidrome.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` (not on `/rest/`) |
| observability | <span class="fqdn" data-host="grafana">grafana.&lt;domain&gt;</span> · <span class="fqdn" data-host="grafana.local">grafana.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| peanut | <span class="fqdn" data-host="peanut.local">peanut.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| pihole | <span class="fqdn" data-host="pihole.local">pihole.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| prowlarr | <span class="fqdn" data-host="prowlarr.local">prowlarr.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| qbittorrent | <span class="fqdn" data-host="qbittorrent.local">qbittorrent.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| qui | <span class="fqdn" data-host="qui">qui.&lt;domain&gt;</span> · <span class="fqdn" data-host="qui.local">qui.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| radarr | <span class="fqdn" data-host="radarr">radarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="radarr.local">radarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| slskd | <span class="fqdn" data-host="slskd.local">slskd.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| sonarr | <span class="fqdn" data-host="sonarr">sonarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="sonarr.local">sonarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| speedtest | <span class="fqdn" data-host="speedtest.local">speedtest.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| texbrain | <span class="fqdn" data-host="texbrain.local">texbrain.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| tft-assistant | <span class="fqdn" data-host="tft">tft.&lt;domain&gt;</span> · <span class="fqdn" data-host="tft.local">tft.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| tft-dev | <span class="fqdn" data-host="tft-dev.local">tft-dev.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| vault-mcp | `vault-mcp.<domain>` · `vault-mcp.local.<domain>` (no browser page) | LAN + public | `rate-limit`, `vault-mcp-anthropic-only` (public only) |
| wg-easy | <span class="fqdn" data-host="wg-easy.local">wg-easy.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| zigbee2mqtt | <span class="fqdn" data-host="zigbee2mqtt.local">zigbee2mqtt.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |

## Reading the middleware column

`rate-limit` is applied by the route builder in `edge.py` to every route. `authelia` is present unless the inventory entry sets `auth_exempt`, and it is what makes a request meet the SSO gate. A path listed as `not on` skips that gate, because its callers hold no session, and the app checks them itself. `not on public` means the public name alone skips it. The column leaves out `session-strip`, which removes the sign-in cookies on every route but the portal's. **An Authelia redirect fires in the middleware, before Traefik proxies to the workload** — so a 302 from a route proves the edge is up, and nothing about whether the backend is healthy.
