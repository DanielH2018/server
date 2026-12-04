---
generated_from: scripts/docs/reference/networking.py
generated_at: 2026-12-04 18:17 UTC
generated_sha: 7ddcf33fc
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/networking.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Networking

How a request reaches a workload, what it runs on, and the route each service answers on.

## Topology

![Homelab infrastructure map](../assets/generated/infra-map.svg)

The diagram's *shape* is fixed. The request path, the two cluster nodes, the Longhorn backup chain and the Pi's LAN-only plane live in role templates and Traefik middleware rather than in `containers_list`, so they cannot be derived. Every name, address, count and status colour on it is read from the inventory and the live cluster.

A box whose status colour reads unknown was not reachable when the diagram was generated. The render degrades to declared-only rather than failing, so a partial map is expected after a cluster restart and is not itself a fault.

`scripts/infra_map/gen_infra_map.py --format svg` writes the image. The same script's default HTML output is the standalone artifact page at `~/.claude/artifacts/homelab-infra-map.html`, which carries the live-state tables this page does not.

## Routes

44 routed k8s service(s).

!!! note "The domain is filled in by your browser"
    A route answers on the LAN name, the public name or both, and a static page cannot know which one you are on, so the generator writes `<domain>`. On the docs site the routes below become links, built from the domain of the URL you are reading this on — so you get LAN links on the LAN name and public links on the public one.


11 route(s) are LAN-only, and the rest answer on both names. The absent Host rule is what keeps a LAN-only route off the internet, not DNS — the Cloudflare wildcard resolves any name.

| Service | Host | Route | Reachable from | Middlewares |
|---|---|---|---|---|
| airflow | daniel-box | <span class="fqdn" data-host="airflow">airflow.&lt;domain&gt;</span> · <span class="fqdn" data-host="airflow.local">airflow.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| artifacts | daniel-box | <span class="fqdn" data-host="artifacts">artifacts.&lt;domain&gt;</span> · <span class="fqdn" data-host="artifacts.local">artifacts.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| authelia | daniel-box | <span class="fqdn" data-host="auth">auth.&lt;domain&gt;</span> · <span class="fqdn" data-host="auth.local">auth.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| bazarr | daniel-box | <span class="fqdn" data-host="bazarr.local">bazarr.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| bento-pdf | daniel-box | <span class="fqdn" data-host="bento-pdf">bento-pdf.&lt;domain&gt;</span> · <span class="fqdn" data-host="bento-pdf.local">bento-pdf.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| code-server | daniel-box | <span class="fqdn" data-host="code-server">code-server.&lt;domain&gt;</span> · <span class="fqdn" data-host="code-server.local">code-server.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| crowdsec | daniel-box | <span class="fqdn" data-host="crowdsec-lapi.local">crowdsec-lapi.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit` |
| deploy-ui | daniel-box | <span class="fqdn" data-host="deploy">deploy.&lt;domain&gt;</span> · <span class="fqdn" data-host="deploy.local">deploy.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| docs | daniel-box | <span class="fqdn" data-host="docs">docs.&lt;domain&gt;</span> · <span class="fqdn" data-host="docs.local">docs.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| freshrss | daniel-box | <span class="fqdn" data-host="freshrss">freshrss.&lt;domain&gt;</span> · <span class="fqdn" data-host="freshrss.local">freshrss.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| headlamp | daniel-box | <span class="fqdn" data-host="headlamp">headlamp.&lt;domain&gt;</span> · <span class="fqdn" data-host="headlamp.local">headlamp.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| home-assistant | daniel-box | <span class="fqdn" data-host="home-assistant">home-assistant.&lt;domain&gt;</span> · <span class="fqdn" data-host="home-assistant.local">home-assistant.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| homepage | daniel-box | <span class="fqdn" data-host="homepage">homepage.&lt;domain&gt;</span> · <span class="fqdn" data-host="homepage.local">homepage.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| ical-proxy | daniel-box | <span class="fqdn" data-host="ical-proxy.local">ical-proxy.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit` |
| jellyfin | daniel-box | <span class="fqdn" data-host="jellyfin">jellyfin.&lt;domain&gt;</span> · <span class="fqdn" data-host="jellyfin.local">jellyfin.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| karakeep | daniel-box | <span class="fqdn" data-host="karakeep">karakeep.&lt;domain&gt;</span> · <span class="fqdn" data-host="karakeep.local">karakeep.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia`, `csp-karakeep` |
| karma | daniel-box | <span class="fqdn" data-host="karma">karma.&lt;domain&gt;</span> · <span class="fqdn" data-host="karma.local">karma.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| lidarr | daniel-box | <span class="fqdn" data-host="lidarr">lidarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="lidarr.local">lidarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| littlelink | daniel-box | <span class="fqdn" data-host="www">www.&lt;domain&gt;</span> · <span class="fqdn" data-host="www.local">www.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| loki-homelab | daniel-box | <span class="fqdn" data-host="loki-homelab.local">loki-homelab.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit` |
| longhorn-ui | daniel-box | <span class="fqdn" data-host="longhorn.local">longhorn.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| maintainerr | daniel-box | <span class="fqdn" data-host="maintainerr">maintainerr.&lt;domain&gt;</span> · <span class="fqdn" data-host="maintainerr.local">maintainerr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| n8n | daniel-box | <span class="fqdn" data-host="n8n">n8n.&lt;domain&gt;</span> · <span class="fqdn" data-host="n8n.local">n8n.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| navidrome | daniel-box | <span class="fqdn" data-host="navidrome">navidrome.&lt;domain&gt;</span> · <span class="fqdn" data-host="navidrome.local">navidrome.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| observability | daniel-box | <span class="fqdn" data-host="grafana">grafana.&lt;domain&gt;</span> · <span class="fqdn" data-host="grafana.local">grafana.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| peanut | daniel-box | <span class="fqdn" data-host="peanut">peanut.&lt;domain&gt;</span> · <span class="fqdn" data-host="peanut.local">peanut.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| pihole | daniel-box | <span class="fqdn" data-host="pihole">pihole.&lt;domain&gt;</span> · <span class="fqdn" data-host="pihole.local">pihole.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| prowlarr | daniel-box | <span class="fqdn" data-host="prowlarr.local">prowlarr.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| qbittorrent | daniel-box | <span class="fqdn" data-host="qbittorrent">qbittorrent.&lt;domain&gt;</span> · <span class="fqdn" data-host="qbittorrent.local">qbittorrent.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| qui | daniel-box | <span class="fqdn" data-host="qui">qui.&lt;domain&gt;</span> · <span class="fqdn" data-host="qui.local">qui.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| radarr | daniel-box | <span class="fqdn" data-host="radarr">radarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="radarr.local">radarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| scrutiny | daniel-box | <span class="fqdn" data-host="scrutiny">scrutiny.&lt;domain&gt;</span> · <span class="fqdn" data-host="scrutiny.local">scrutiny.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| slskd | daniel-box | <span class="fqdn" data-host="slskd.local">slskd.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| sonarr | daniel-box | <span class="fqdn" data-host="sonarr">sonarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="sonarr.local">sonarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| speedtest | daniel-box | <span class="fqdn" data-host="speedtest.local">speedtest.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| tdarr | daniel-box | <span class="fqdn" data-host="tdarr">tdarr.&lt;domain&gt;</span> · <span class="fqdn" data-host="tdarr.local">tdarr.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| texbrain | daniel-box | <span class="fqdn" data-host="texbrain">texbrain.&lt;domain&gt;</span> · <span class="fqdn" data-host="texbrain.local">texbrain.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| tft-assistant | daniel-box | <span class="fqdn" data-host="tft">tft.&lt;domain&gt;</span> · <span class="fqdn" data-host="tft.local">tft.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| tft-dev | daniel-box | <span class="fqdn" data-host="tft-dev.local">tft-dev.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `authelia` |
| traefik | daniel-box | <span class="fqdn" data-host="traefik.local">traefik.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit` |
| vault-mcp | daniel-box | <span class="fqdn" data-host="vault-mcp">vault-mcp.&lt;domain&gt;</span> · <span class="fqdn" data-host="vault-mcp.local">vault-mcp.local.&lt;domain&gt;</span> | LAN + public | `rate-limit` |
| vaultwarden | daniel-box | <span class="fqdn" data-host="vaultwarden.local">vaultwarden.local.&lt;domain&gt;</span> (LAN only) | LAN only | `rate-limit`, `vaultwarden-lan-only` |
| wg-easy | daniel-box | <span class="fqdn" data-host="wg-easy">wg-easy.&lt;domain&gt;</span> · <span class="fqdn" data-host="wg-easy.local">wg-easy.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |
| zigbee2mqtt | daniel-box | <span class="fqdn" data-host="zigbee2mqtt">zigbee2mqtt.&lt;domain&gt;</span> · <span class="fqdn" data-host="zigbee2mqtt.local">zigbee2mqtt.local.&lt;domain&gt;</span> | LAN + public | `rate-limit`, `authelia` |

## Reading the middleware column

`rate-limit` is applied by the shared macro to every route. `authelia` is present unless the inventory entry sets `auth_exempt`, and it is what makes a request meet the SSO gate. **An Authelia redirect fires in the middleware, before Traefik proxies to the workload** — so a 302 from a route proves the edge is up, and nothing about whether the backend is healthy.
