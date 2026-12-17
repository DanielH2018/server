# External dependencies: router, Cloudflare and accounts

The lab depends on settings that no render, package or cron in this repo writes. The router,
the Cloudflare zone and a set of third-party accounts hold them. This page lists each setting
and what breaks without it. The repository is public, so the page names no public IP
address, account identifier or email address. The values live in the password manager or
the console that owns them.

## Router

The router holds four forwards from the internet. A forward that names a host's address
needs that address to stay fixed, so a rebuilt host on new hardware needs its forward and its
DHCP reservation corrected.

- **80/tcp and 443/tcp to daniel-box.** Traefik serves every public route there. Without the
  forward every public `<svc>.<domain>` name fails at Cloudflare with an origin error. The
  LAN and WireGuard paths keep working. *The Traefik record*'s origin-pull section
  ([`docs/edge/traefik-plugins-and-startup.md`](traefik-plugins-and-startup.md)) covers what
  the edge checks on these connections.
- **51820/udp to daniel-box.** The cluster's wg-easy (`k8s/roles/wg-easy/`) listens there.
  It is the endpoint a client is given by default. Without the forward a client away from
  home reaches nothing over that tunnel.
- **51822/udp to daniel-pi.** The Pi's wg-easy
  (`hosts/components/pi-compose/services/wg-easy/compose.yaml.j2`) listens there. It is the
  backup way in when the cluster's endpoint is down. The operator confirmed this forward on
  2026-12-16. That is the operator's statement, not a test from outside the LAN.
  Without the forward, a cluster outage leaves no remote way in.
- **2456-2457/udp to daniel-box.** Valheim's game and Steam query ports. The forward targets
  the node's own address, not a MetalLB VIP, because the router can forward only to a device
  it knows from DHCP or ARP (`k8s/roles/valheim/CLAUDE.md`). Without it nobody outside the LAN
  can join the server.

The router also holds two address settings:

- **The Pi's DHCP reservation.** The reserved address must equal `server_ip` in
  `hosts/daniel-pi/vars.yml`, because no package pins the address. A mismatch breaks ssh,
  the 51822/udp forward and every check that names the Pi.
- **The MetalLB pool outside the DHCP scope.** `k3s_metallb_pool` in
  `k8s/roles/metallb/defaults/main.yml` and `k3s_metallb_ingress_vip` in `k8s/vars.yml` must
  sit outside the range the router hands out. Otherwise the router can lease a VIP to another
  device, and the edge or LAN DNS answers from the wrong machine.

## Cloudflare

**Cloudflare is both the domain's registrar and its DNS host.** The operator confirmed this
on 2026-12-16, and the public RDAP record agrees. Losing that one account loses the domain and
every record in it. Its login and 2FA recovery codes are in break-glass kit item 5.

The zone holds these records and settings:

- **The proxied apex record.** `cloudflare-ddns-proxied` keeps it on the home WAN address
  (`k8s/roles/cloudflare-ddns/builder.py:manifests`).
- **The DNS-only `valheim.<domain>` and `wireguard.<domain>` A records.**
  `cloudflare-ddns-direct` keeps both on the home WAN address, and creates either one that is
  missing. Both are DNS-only because Cloudflare's proxy carries no UDP. Every client config of
  both wg-easy instances names `wireguard.<domain>` as the endpoint. Cloudflare refuses an A
  record beside a CNAME of the same name, so a hand-made CNAME at either name stops its
  update. On 2026-12-17 `wireguard.<domain>` was a DNS-only CNAME to the apex. The operator
  deletes that CNAME in the console once the updater that names `wireguard.<domain>` is
  deployed, and the updater's next cycle creates the A record. Until then
  `CloudflareDdnsUpdateFailing` fires on the refused create. Filed for later:
  [#12486](https://github.com/DanielH2018/server/issues/12486) tracks the deletion.
- **The public service names, `<svc>.<domain>`.** They must be proxied, so that Traefik's
  origin-pull check and CrowdSec see Cloudflare in front of every public request. A public
  lookup of a name no service uses answers with Cloudflare's proxy addresses, so the zone
  holds a proxied `*.<domain>` wildcard. Public DNS cannot show whether a service also has a
  record of its own. It also cannot show whether the wildcard is a CNAME to the apex, which
  follows the WAN address, or an A record that the operator updates by hand (unverified,
  2026-12-17). Filed for later: [#12489](https://github.com/DanielH2018/server/issues/12489)
  asks the operator to read it in the console.
- **The DNS-only `*.local.<domain>` wildcard.** It is made by hand and answers the cluster's
  private ingress VIP. CoreDNS and daniel-box's host resolver fall back to public resolvers
  during a Pi-hole outage, and this record is what keeps `.local.` names resolving then. The
  `DECIDED` block at the top of
  `k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2` holds the ruling not to remove
  it.
- **The ForwardEmail MX and TXT records.** `docs/services/email-to-rss.md` lists them.
  Without them mail to the domain bounces and the email-to-RSS feeds stop.
- **Authenticated Origin Pulls on the zone.** Cloudflare presents its origin-pull client
  certificate on every origin connection, and each public route names the
  `cloudflare-origin-pull` TLSOption. With the setting off, every public route fails its TLS
  handshake. The origin-pull section of
  [`docs/edge/traefik-plugins-and-startup.md`](traefik-plugins-and-startup.md) has the
  detail.
- **The DNS API token.** `cloudflare_dns_token` in SOPS lets `cloudflare-ddns` write the two
  DDNS sets and lets ACME issuance answer its DNS-01 challenge. A revoked token stops both
  record updates and certificate renewal.
- **R2 and the email-to-RSS Worker.** The daily Longhorn backup tier and the off-box etcd
  snapshots are in R2, and the email-to-RSS Worker runs on Cloudflare Workers. Both are in the
  same account.

## Accounts

Each account below is a console login the password manager holds. Losing one leaves its
part of the lab running until a token in SOPS needs regenerating, then nothing can replace
the token. Break-glass kit item 5 carries the same list.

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
