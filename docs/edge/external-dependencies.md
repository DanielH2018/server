# External Dependencies

The lab depends on settings that nothing in this repo writes. The router, the Cloudflare zone and
a set of third-party accounts hold them. This page lists each setting and what breaks without it.
The repository is public, so the page names no public IP address, account identifier or email
address. Those values live in the password manager or the console that owns them.

## Router

The lab needs these forwards from the internet. A forward that names a host's address needs that
address to stay fixed. After you rebuild a host on new hardware, correct its forward and its DHCP
reservation.

- **80/tcp and 443/tcp to daniel-box.** Traefik serves every public route there. Without the
  forward every public `<svc>.<domain>` name fails at Cloudflare with an origin error. The LAN and
  WireGuard paths keep working.
  [Only Cloudflare can open a public name](traefik-plugins-and-startup.md#only-cloudflare-can-open-a-public-name)
  says what Traefik checks on these connections.
- **51820/udp to daniel-box.** The cluster's wg-easy (`k8s/roles/wg-easy/`) listens there, and a
  client gets this endpoint by default. Without the forward, a client away from home reaches
  nothing over that tunnel.
- **51822/udp to daniel-pi0.** The Pi's own WireGuard (`hosts/components/pi-wireguard/`) listens
  there, as the backup way in when the cluster's endpoint is down. Without the forward, a cluster
  outage leaves no remote way in. The operator confirmed this forward on 2026-12-16, and has
  connected a phone through this VPN from outside the LAN.
- **2456-2457/udp to daniel-box.** Valheim's game and Steam query ports. The forward targets the
  node's own address and not a MetalLB VIP, because the router can forward only to a device it
  knows from DHCP or ARP (`k8s/roles/valheim/CLAUDE.md`). Without it nobody outside the LAN can
  join the server.

The router also holds these address settings:

- **Every pinned node address, outside the DHCP scope or reserved.** Each server sets its own
  address and does not ask the router for it. The addresses are `server_ip` in
  `hosts/daniel-box/vars.yml`, `hosts/daniel-server/vars.yml` and `hosts/daniel-pi5/vars.yml`, and
  `k3s_node_wifi_standby_address` in `hosts/daniel-box/vars.yml`. If the router leases one to
  another device, that node drops off the network.
- **The Pi's DHCP reservation.** The reserved address must equal `server_ip` in
  `hosts/daniel-pi0/vars.yml`, because no package pins the address. A mismatch breaks ssh, the
  51822/udp forward and every check that names the Pi.
- **The MetalLB pool outside the DHCP scope.** `k3s_metallb_pool` and `k3s_metallb_ingress_vip`
  in `k8s/vars.yml` must sit outside the range the router hands out. Otherwise the router can
  lease a VIP to another device, and the edge or LAN DNS answers from the wrong machine.

## Cloudflare

**Cloudflare is both the domain's registrar and its DNS host.** Losing that one account loses the
domain and every record in it. Its login and 2FA recovery codes are in break-glass kit item 5.

The zone holds these records and settings:

- **The proxied apex record.** `cloudflare-ddns-proxied` keeps it on the home WAN address
  (`k8s/roles/cloudflare-ddns/builder.py:manifests`).
- **The DNS-only `valheim.<domain>` and `wireguard.<domain>` A records.**
  `cloudflare-ddns-direct` keeps both on the home WAN address, and creates either one that is
  missing. Both are DNS-only because Cloudflare's proxy carries no UDP. Every client config of
  both VPN servers names `wireguard.<domain>` as the endpoint. Cloudflare refuses an A
  record beside a CNAME of the same name, so a hand-made CNAME at either name stops its
  update.
- **The public service names, `<svc>.<domain>`.** They must be proxied, so that Cloudflare stands
  in front of every public request for Traefik's origin-pull check and CrowdSec. The zone holds a
  proxied `*.<domain>` wildcard, a CNAME to the apex. It follows the WAN address with the apex, so
  a WAN change needs no edit to it. Public DNS cannot show whether a service also has a record of
  its own.
- **The DNS-only `*.local.<domain>` wildcard.** You make it by hand, and it answers the cluster's
  private ingress VIP. CoreDNS and daniel-box's host resolver fall back to public resolvers during
  a Pi-hole outage, and this record keeps `.local.` names resolving then. The `DECIDED` block at
  the top of `k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2` holds the ruling not to
  remove it.
- **The ForwardEmail MX and TXT records.** `docs/services/email-to-rss.md` lists them.
  Without them mail to the domain bounces and the email-to-RSS feeds stop.
- **DNSSEC, which is on.** Changing the domain's nameservers while it is on breaks every name in
  the zone. To move the domain or its DNS, first turn DNSSEC off in Cloudflare, then wait until
  `dig DS <domain>` returns nothing. Turn it on again after the move.
- **Authenticated Origin Pulls on the zone.** Cloudflare presents its origin-pull client
  certificate on every origin connection, and each public route names the
  `cloudflare-origin-pull` TLSOption. With the setting off, every public route fails its TLS
  handshake.
  [Only Cloudflare can open a public name](traefik-plugins-and-startup.md#only-cloudflare-can-open-a-public-name)
  has the detail.
- **The DNS API token.** `cloudflare_dns_token` in SOPS lets `cloudflare-ddns` write the two
  DDNS sets and lets ACME issuance answer its DNS-01 challenge. A revoked token stops both
  record updates and certificate renewal.
- **R2 and the email-to-RSS Worker.** The daily Longhorn backup tier and the off-box etcd
  snapshots are in R2, and the email-to-RSS Worker runs on Cloudflare Workers. Both are in the
  same account.

## Accounts

The password manager holds a console login for each account below. If you lose one, its part of
the lab keeps running until a token in SOPS needs regenerating, and then nothing can replace the
token. Break-glass kit item 5 carries the same list.

- **Cloudflare:** registrar, DNS, R2 and Workers, as above.
- **Backblaze B2:** the weekly Longhorn backup target
  ([`docs/recovery/longhorn-disaster-recovery.md`](../recovery/longhorn-disaster-recovery.md)).
- **GitHub:** the repository, CI, GHCR images and the issue register.
- **Healthchecks.io:** the dead-man pings. Its check periods and grace settings exist only in
  that console
  ([`docs/monitoring/alerting/healthchecks-io-deadman.md`](../monitoring/alerting/healthchecks-io-deadman.md)).
- **Uptime Robot:** the off-box monitors that see the lab from outside
  ([`docs/monitoring/alerting/uptime-robot-monitors.md`](../monitoring/alerting/uptime-robot-monitors.md)).
- **Discord:** the server whose webhooks receive alerts. Several SOPS keys hold webhook URLs,
  such as `discord_alert_webhook`.
- **The Gmail sender:** the account Alertmanager sends mail through
  (`k8s/roles/observability/templates/config/alertmanager.yml.j2`).
- **Mullvad:** the VPN account the download clients route through (`mullvad_account` in SOPS,
  `k8s/roles/qbittorrent/`, `k8s/roles/slskd/`).
- **ForwardEmail:** mail reception for email-to-RSS (`docs/services/email-to-rss.md`).
- **Bitwarden's push relay:** Vaultwarden sends mobile push notifications through it with the
  installation ID and key from bitwarden.com/host (`k8s/roles/vaultwarden/builder.py`).
- **Anthropic:** the API account behind `karakeep_anthropic_api_key`, which Karakeep's AI tagger
  uses (`k8s/roles/karakeep/`).
- **Riot:** the developer account behind `riot_api_key` (`k8s/roles/tft-assistant/`).
- **Soulseek:** the account slskd signs in with (`k8s/roles/slskd/`).
- **Spotify:** the account Lidarr's Spotify lists sign in with (`k8s/roles/lidarr/`). SOPS
  holds no token for it.
