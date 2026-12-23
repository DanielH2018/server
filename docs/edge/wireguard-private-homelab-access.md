# Private homelab access over WireGuard (alongside Mullvad)

Reach the homelab without tripping its CrowdSec WAF, while keeping Mullvad as the
everyday VPN. Route **only** homelab-bound traffic through the personal WireGuard
tunnel (wg-easy) and access services via their internal `.local` names — never via
the public Cloudflare path. No privacy/security compromise.

## Why this works

- **Public path** = Mullvad exit → Cloudflare → Traefik → CrowdSec. Traefik trusts
  Cloudflare's `X-Forwarded-For`, so CrowdSec judges your (rotating, shared-datacenter)
  Mullvad exit IP and auto-bans burst browsing → 403s.
- **Private path** = personal WireGuard → `<svc>.local.daniel-hunter.com` → Traefik
  directly. Bypasses Cloudflare **and** CrowdSec, arrives from a stable private IP
  (which CrowdSec whitelists by default), and is still authenticated (WireGuard keys +
  Authelia one_factor on `.local`).

The personal tunnel's handshake to the public endpoint still rides **over** Mullvad on
desktop, so your real ISP IP is never exposed to anything.

## Homelab-side facts (already configured — do not change)

<!-- Generated from group_vars and the two hosts' containers_list; edit those. -->
--8<-- "assets/generated/fragments/lan-addresses.md"

| Thing | Value |
|---|---|
| WireGuard endpoint | `wireguard.daniel-hunter.com` on the daniel-box UDP port above → wg-easy on `daniel-box` (k8s) |
| wg-easy admin UI | `https://wg-easy.daniel-hunter.com` (behind Authelia) |
| Service URLs | `https://<name>.local.daniel-hunter.com` → the k3s ingress VIP above |
| `.local` auth portal | `https://auth.local.daniel-hunter.com` (one_factor) |
| New-client DNS default | The Pi-hole DNS VIP in the first table (`default_dns: {{ dns_k8s_vip }}` on wg-easy's `compose_services` entry) |

### One ingress IP

Pi-hole's `local.<domain>` wildcard answers the cluster ingress VIP for everything
(`pihole_wildcard_ip = k3s_metallb_ingress_vip` in `k8s/roles/pihole/builder.py:configmap`).

- **Let Pi-hole resolve** and you need no per-service mapping at all, because one wildcard covers
  every `.local` name.
- The hosts-file option in A3 and the `AllowedIPs` narrowing in A2 (the two places that name IPs by
  hand) need **`10.0.0.240`**, plus `10.0.0.243` if you point at Pi-hole.
- `daniel-pi` runs a second wg-easy on `51822/udp`, and the router forwards that port to the Pi.
  It is the backup way in when the cluster's endpoint above is down, not the endpoint to give
  a client by default. Its admin UI on `51821/tcp` stays LAN-only.
  [External dependencies](external-dependencies.md#router) lists every router forward.

---

## Part A — Desktop: Mullvad + personal WG at the same time (split tunnel)

### A1. Get a client config *(you, in a browser)*
1. While Mullvad is up, open `https://wg-easy.daniel-hunter.com` and log in.
2. Create a client named `desktop-split` and **download its `.conf`**.
3. Hand the `.conf` to your local Claude for editing.

### A2. Edit the `.conf` into a split tunnel *(Claude)*
Change **only** `AllowedIPs` (and the DNS line per A3); leave keys/Address untouched:
```ini
[Interface]
PrivateKey = <unchanged>
Address    = 10.8.0.x/24            # as issued
# DNS line — see A3

[Peer]
PublicKey           = <unchanged>
PresharedKey        = <unchanged>
Endpoint            = wireguard.daniel-hunter.com:51820
AllowedIPs          = 10.0.0.0/24, 10.8.0.0/24     # was 0.0.0.0/0, ::/0
PersistentKeepalive = 25
```
The `AllowedIPs` narrowing is what makes it a split tunnel: only the home LAN and WG peers
route into this tunnel; everything else keeps Mullvad's default route. The whole `/24` is
the right default **when away from home** — it covers the ingress VIP `10.0.0.240`, the DNS
VIP `10.0.0.243`, and anything that moves later, and costs no privacy since
the range is entirely private. `AllowedIPs` decides what enters the tunnel, so an IP
missing here leaks out via Mullvad's default route and fails with a **timeout**, not a DNS
error.

> **Do not use `10.0.0.0/24` on a client that is itself on the home LAN.** `wg-quick`
> installs that route at metric 0, which beats the connected route on the physical NIC
> (metric ~100). Every LAN destination — including the gateway `10.0.0.1`, and `10.0.0.240`
> which was directly reachable to begin with — then hairpins out to the WireGuard endpoint
> and back. On a LAN client, either bring the tunnel down (nothing needs it; the VIPs are
> directly reachable) or list single hosts: `AllowedIPs = 10.0.0.240/32, 10.0.0.243/32,
> 10.8.0.0/24`.

### A3. DNS — pick ONE (both keep general DNS on Mullvad → no leak)
- **Strict, any OS — hosts file.** Delete the `DNS =` line. Add to the OS hosts file
  (`/etc/hosts`, or `C:\Windows\System32\drivers\etc\hosts`). Every service is on the one
  ingress VIP now:
  ```
  10.0.0.240 auth.local.daniel-hunter.com    # REQUIRED (login redirect)
  10.0.0.240 homepage.local.daniel-hunter.com
  10.0.0.240 jellyfin.local.daniel-hunter.com
  # ...add the services you actually use
  ```
  Hosts files don't support wildcards, so list each name you use. They never emit a DNS
  query, so general DNS stays entirely on Mullvad — but that is also the trap: a name you
  **forget** to list emits no local query either. It falls straight through to Mullvad's
  resolver, which won't return a `10.0.0.x` answer, and the browser shows **"Server not
  found"** for it. A new or newly migrated service reaching you as a DNS failure is this, not an
  outage — check the file before you debug the homelab.
- **Linux convenience — split-DNS *(recommended)*.** Keep
  `DNS = 10.0.0.243, local.daniel-hunter.com`. With `systemd-resolved` + `wg-quick`, the
  trailing domain makes Pi-hole authoritative **only** for `*.local.daniel-hunter.com`;
  every other lookup stays on Mullvad's resolver. Pi-hole answers the whole
  `local.<domain>` space from one wildcard, so any new service just works — no client-side
  edit, ever. Prefer this over the hosts file unless your OS can't do split-DNS.

### A4. Import & run *(Claude/you)*
- Import the edited `.conf` into the standard **WireGuard** app (not the Mullvad app) as a
  separate tunnel.
- In the **Mullvad** app, enable **Settings → VPN settings → Local network sharing** — the
  kill switch otherwise blocks the personal tunnel from reaching `10.0.0.0/24`.
- Activate the WireGuard tunnel with Mullvad still connected.

### A5. Verify
- `wg show` lists both interfaces; the personal one shows a recent handshake.
- `curl -I https://homepage.local.daniel-hunter.com` → `200`/`302` (auth redirect), **not** `403`.
- `curl -I https://auth.local.daniel-hunter.com` → `200`. This passes only if `10.0.0.240`
  both resolves and routes, so it catches a stale hosts file or an `AllowedIPs` that still
  names the retired `10.0.0.161` edge.
- `https://am.i.mullvad.net` still shows a **Mullvad** exit → general traffic untouched.
- Browse the dashboard hard → no 403 (CrowdSec isn't in this path).

Distinguishing the two failure modes: **"Server not found"** is DNS (hosts file / split-DNS
— A3), a **timeout** is routing (`AllowedIPs` — A2). `dig +short <name> @10.0.0.243` from
the client separates them: an answer means Pi-hole is fine and the problem is on your end.

### A6. If Mullvad's firewall blocks it
Some Mullvad builds drop secondary-tunnel traffic even with local sharing on. If `.local`
is unreachable while Mullvad is up: re-check "Local network sharing"; test with lockdown
mode off; otherwise fall back to the toggle approach (Part B) on desktop too.

**Mullvad rejects port 53 to every resolver but its own, and enabling "Local network
sharing" does not change that.** The LAN-sharing rule exists, but it is ordered *below* the
DNS reject, and nftables stops at the first terminal match. From a real ruleset
(`sudo nft list ruleset`), in evaluation order:

```
oif "wg0-mullvad" udp dport 53 ip daddr 10.64.0.1 accept   # Mullvad's own resolver only
oif "wg0-mullvad" tcp dport 53 ip daddr 10.64.0.1 accept
udp dport 53 reject                                        # everything else
tcp dport 53 reject with tcp reset                         # -> "connection refused"
oif "wg0-mullvad" accept
ip daddr 10.0.0.0/8 accept                                 # local network sharing, too late
```

So LAN **HTTP** to `10.0.0.240:80` falls through to the `10.0.0.0/8` accept and works, while
LAN **DNS** to `10.0.0.243:53` is rejected two rules earlier and never reaches it. That
asymmetry is the whole confusion: the resolver looks dead while every other port on the same
host answers. `reject with tcp reset` is what produces `connection refused` rather than a
timeout.

The diagnostic that identifies it in one step is **to probe `:53` on a host the homelab
doesn't control** — the ISP gateway:

```bash
dig +short +time=3 @10.0.0.1 example.com     # refused too? → it's local, not the homelab
dig +short +time=3 @10.0.0.243 jellyfin.local.daniel-hunter.com
```

If *both* refuse, nothing server-side is wrong: no homelab config can make `10.0.0.1`
refuse. `connection refused` (rather than a timeout) confirms it further — that RST is
generated locally, by the client's own packet filter. Check with
`sudo nft list ruleset | grep -B2 -A2 'dport 53'`, and confirm by disconnecting Mullvad and
re-running the `dig`.

This is worth internalising: Pi-hole is a single-host service, so a `:53` failure that
reproduces against *multiple* IPs was never Pi-hole. Diagnose the client first.

Once identified, pick one:

1. **Toggle Mullvad off** while using the homelab. Everything resolves via Pi-hole with no
   config, migrated services included. Simplest, and the desktop equivalent of Part B.
2. **Hosts file** for the few names you always need. Works with Mullvad *up*, because a
   hosts entry emits no DNS query and so never meets the `:53` block. Costs a line per
   service — see A3.
3. **Mullvad → custom DNS = `10.0.0.243`.** Works with Mullvad up, but **avoid it**: all
   DNS then exits via the LAN to unbound, which recurses from the home IP while HTTP still
   exits via Mullvad. That correlation is exactly what A3's split-DNS design prevents.

**On the home LAN, don't run the tunnel at all.** The VIPs are directly reachable there, so `wg0` adds nothing and brings the A2 hairpin hazard with it.
Part A is for remote access.

---

## Part B — Mobile: one VPN at a time → toggle

iOS/Android permit only one active VPN tunnel, so Mullvad and the personal WG can't run
together.
1. In `wg-easy.daniel-hunter.com`, create a `phone` client and scan its QR into the
   WireGuard app. It already carries `DNS = 10.0.0.243` and full-tunnel
   `AllowedIPs = 0.0.0.0/0` — **leave as-is**.
2. Keep Mullvad on day-to-day. When you need the homelab, turn Mullvad **off** and the
   WireGuard (homelab) tunnel **on**; `.local` names resolve via Pi-hole and load.
3. While the homelab tunnel is on, that session egresses via home (not Mullvad) — the
   accepted per-platform trade-off. Switch back to Mullvad when done.

---

## Server-side networking (already handled — don't undo)
wg-easy is a **k8s workload on `daniel-box`** (`k8s/roles/wg-easy/`, entry in
`k8s/services.yml`), reached on `51820/udp` — the router forward was moved to this
node with the rest of the edge.

The old **Docker-bridge hairpin hazard is gone.** It applied when wg-easy was a container on
`daniel-server` sharing a bridge with the services behind host-published ports: the reply
returned across the bridge, bypassed the host's reverse-NAT, and conntrack dropped it. That
was why wg-easy was pinned to the `monitoring` network. Post-migration, a WG client's traffic
goes to the MetalLB VIPs and is routed by the cluster, so there is no bridge to hairpin over.

Practical upshot: **a service timing out over WG is now almost always `AllowedIPs` (A2)**,
not a bridge-placement problem. Don't go looking for the old `monitoring`-network rule — the
Pi's wg-easy on `51822/udp` is the only Docker copy left, and it isn't on this path.

## Notes
- You still authenticate everywhere: WireGuard keypair + Authelia one_factor on `.local`.
  Nothing is exposed unauthenticated.
- The Mullvad `/32` whitelist on the homelab WAF stays as a fallback. Once the
  private path is habitual it can be removed (a WAF improvement) — coordinate with the
  homelab operator before doing so.
- This adds a private path; it changes nothing about the public path's security.

## Retired: the server's bcrypt admin auth

**HISTORY — the server's bcrypt admin auth.** The server's wg-easy entry carried `password_hash: "{{ wg_easy_password_hash }}"`, which fed the compose `PASSWORD_HASH` env from 2026-07-04 and closed an admin UI that was otherwise unauthenticated to every `monitoring`-net neighbour. The k3s migration retired that mechanism on 2026-08-14, because the k8s wg-easy v15 keeps credentials in its own SQLite DB. The operator removed `wg_easy_password_hash` from `secrets/secrets.yml` and the rotation registry on 2026-08-24 (review M-7), so do not reintroduce that var name expecting it to exist.

The bcrypt `$`-doubling note still applies to any `PASSWORD_HASH` that someone adds to the Pi's
service file, which would be the only use of that variable. The service file's header says how.

## The Pi's wg-easy healthcheck: why the block carries no `test:`

The `wg-easy/wg-easy` image ships its own Docker `HEALTHCHECK`
(`wg show | grep -q interface`). The compose `healthcheck:` block on the Pi sets
`interval`/`timeout`/`retries` from `container_healthcheck_*` and omits `test:` on purpose, so
dockerd fills `Test` from the image. Verified on daniel-pi's Docker 29.5.3 (2026-09-17, with a
throwaway `docker create`): dockerd's `merge()` in `daemon/commit.go` takes the image's `Test`
when the compose block supplies none.

Two facts decided that (#1921). First, the image's Dockerfile places
`--interval=1m --timeout=5s --retries=3` inside the `CMD` string, so `Config.Healthcheck`
carried no timing and the container ran Docker's 30s/30s/3 defaults — a fourth probe fork rate
that `container_healthcheck_interval` was tuned to remove. Second, the probe's inner
`timeout 5s` bounds only `wg show` itself, not the runc exec that a deploy-window stall delays:
an exec measured at 8.2s end-to-end passed on 2026-09-17, so Docker's own `timeout` is the
limit that decides `unhealthy` under that stall. 60s is what the other Pi probes got from
#1910, and this healthcheck inherits it.

## The Pi's wg-easy in the host package (H5.9)

Since H5.9 the Pi's wg-easy is one service of the `homelab-daniel-pi` package's Compose
project, not an Ansible-era role. The Pi's updater installs
the package, and `homelab-compose.service` runs the project.

- **Where it lives.** The service file is
  `hosts/components/pi-compose/services/wg-easy/compose.yaml.j2`, and its header holds the
  notes that the deleted role's `CLAUDE.md` carried. The entry is in `compose_services` in
  `hosts/daniel-pi/vars.yml`.
- **What did not move.** The WireGuard port is still `51822/udp` on every interface, the admin
  UI is still the Pi's LAN address on `51821/tcp`, and the generated client configs still name
  `wireguard.<domain>:51822`. The Pi's `ufw` needs no rule for either port, because Docker's `nat`
  and FORWARD rules bypass the `ufw` INPUT chain.
- **The keys.** wg-easy v15 keeps its peers and settings in `wg-easy.db`, and writes the
  WireGuard configuration `wg0.conf` from it. `wg0.json` is v14's peer list, which only the
  setup wizard's import reads. All three are in
  `/home/ubuntu/server/containers/wg-easy/config/`, the directory the pi-peer-backup CronJob
  pulls nightly. The move recreates the container and leaves that directory in place. A
  `tmpfiles.d` line for it copies the live mode and owner (755 root), so a rebuilt Pi has the
  directory before the container starts.
- **The seconds of downtime.** compose-adopt removes the old container and `up` creates the new
  one, so tunnels drop for the seconds `up --wait` takes. A client reconnects by itself, because
  `WG_PERSISTENT_KEEPALIVE` is 25 seconds.
- **No secret.** wg-easy reads the plain variable `domain` and no SOPS key, so the move needs no
  `host_secrets.py sync daniel-pi`.

### Access-path proof after the install

H5.5 proved the cluster's wg-easy on `51820/udp` as a way into the homelab while the Pi's
wg-easy is down. The steps below prove that the Pi's own endpoint works after the move. They run
from a LAN session and are **operator-only**. An agent does not run them.

1. **Before merging, hold the updater timer.** On the Pi, run
   `sudo systemctl stop homelab-updater.timer`. Do not reboot the Pi until step 4, because a
   reboot re-arms the timer.
2. **Before merging, record the keys' fingerprint.** On the Pi, run
   `sudo sha256sum /home/ubuntu/server/containers/wg-easy/config/wg0.conf /home/ubuntu/server/containers/wg-easy/config/wg0.json /home/ubuntu/server/containers/wg-easy/config/wg-easy.db`.
   Note the three hashes, which reveal no key. Also note the peer count with
   `docker exec wg-easy wg show wg0 peers | wc -l`.
3. **After the builder publishes the merge commit's package,** run
   `sudo systemctl start homelab-updater.service`. This is the attended install. Reconcile
   re-arms the timer as part of it.
4. **Check the container and the data.**
    - `docker ps --filter name=wg-easy` shows `Up` and `(healthy)` within a few minutes. The
      health probe is the image's `wg show`, and the Pi widens it to a 60s timeout.
    - `docker port wg-easy` shows `51822/udp` on every interface and `51821/tcp` on the Pi's
      LAN address only.
    - The `sha256sum` of step 2 prints the same hashes for `wg0.conf` and `wg0.json`, and the
      peer count is unchanged. The hash of `wg-easy.db` can differ, because wg-easy writes to its
      database while it runs. The file must exist and not be empty.
    - `systemctl is-active homelab-updater.timer` prints `active`.
5. **Connect a client through the Pi's endpoint.** Use a client config that the Pi's instance
   generated before the move, and connect from outside the LAN, such as a phone on cellular
   data. The router forwards `51822/udp` to the Pi, so this proves the path a remote client
   takes.
6. **Read the handshake on the Pi.** Run `docker exec wg-easy wg show wg0`. The peer in use
   shows a `latest handshake` of seconds ago and non-zero `transfer` counters. Record those two
   lines only, and redact the keys.
7. **Reach a LAN-only service through the tunnel.** With the client from step 5 connected from
   outside the LAN, open a service that only the LAN reaches, such as the Pi's admin UI at
   the Pi's LAN address on port `51821`, or `https://<name>.local.<domain>` if the config's
   DNS and `AllowedIPs` cover it. The page loads.
8. **Record the output** of steps 4, 6 and 7 in the PR body or the landing note.

If a step fails, restore the old project from the LAN: revert the move PR, wait for the Pi to
install the reverted package, and let `homelab-compose.service` run the reverted project. Until
then the cluster's endpoint (H5.5) is the only way in.
