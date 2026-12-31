# Private Access with WireGuard

Two WireGuard VPNs lead into the homelab. wg-easy in the cluster (`k8s/roles/wg-easy/`) is the one
you give a device by default. The backup VPN on daniel-pi0 is for when the cluster is down (see
[The Pi's backup VPN](#the-pis-backup-vpn)). This page sets up a client that keeps Mullvad as the
everyday VPN and sends only homelab traffic through WireGuard, to the `.local` names.

For a phone, go to [Part B](#part-b-mobile-one-vpn-at-a-time).

## Why use the private path

- **The public path** is Mullvad exit, Cloudflare, Traefik, CrowdSec. CrowdSec judges the Mullvad
  exit address, which changes and which strangers share. A burst of page loads can get it banned,
  and you see 403s.
- **The private path** is WireGuard, then `<svc>.local.daniel-hunter.com`, then Traefik. It skips
  Cloudflare and arrives from a private address. Traefik still runs its CrowdSec check, but
  CrowdSec does not ban a private address for browsing. You still need a WireGuard key, and
  Authelia still asks you to sign in.

On a desktop, the tunnel to the public endpoint runs inside Mullvad, so your ISP address stays
hidden.

## Addresses and settings

<!-- Generated from group_vars and the two hosts' containers_list; edit those. -->
--8<-- "assets/generated/fragments/lan-addresses.md"

| Thing | Value |
|---|---|
| WireGuard endpoint | `wireguard.daniel-hunter.com` on the daniel-box UDP port above → wg-easy on `daniel-box` (k8s) |
| wg-easy admin UI | `https://wg-easy.local.daniel-hunter.com` (LAN and WireGuard only, behind Authelia) |
| Service URLs | `https://<name>.local.daniel-hunter.com` → the k3s ingress VIP above |
| `.local` auth portal | `https://auth.local.daniel-hunter.com` (one_factor) |
| New-client DNS default | The Pi-hole DNS VIP in the first table |

### One ingress IP

Pi-hole's `local.<domain>` wildcard answers the cluster ingress VIP for every name
(`k3s_metallb_ingress_vip`, in `k8s/roles/pihole/templates/config/pihole-dnsmasq.conf.j2`).

- **Let Pi-hole resolve** and you need no per-service entry.
- **Two places name IP addresses by hand:** the hosts file in A3 and the narrowed `AllowedIPs` in
  A2. Both need `10.0.0.240`, plus `10.0.0.243` if you point at Pi-hole.
- **Give a client wg-easy, not the Pi's VPN.** The router forwards `51822/udp` to the Pi for the
  backup. [External dependencies](external-dependencies.md#router) lists the router forwards.

---

## Part A — Desktop: Mullvad + personal WG at the same time (split tunnel)

### A1. Get a client config *(you, in a browser)*

1. At home, or on a device whose homelab tunnel is up, open
   `https://wg-easy.local.daniel-hunter.com` and log in. The page has no public name, so enrol a
   device before you travel with it.
2. Create a client named `desktop-split` and **download its `.conf`**.
3. Edit the `.conf` yourself in a text editor. **Never give it to a Claude session**, because it
   holds the device's private key.

### A2. Edit the `.conf` into a split tunnel

Change only two lines, `AllowedIPs` and `DNS` (A3).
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
Narrowing `AllowedIPs` makes it a split tunnel: only the home LAN and WireGuard peers go through
it, and everything else keeps Mullvad's route. Away from home, use the whole `/24`. It covers the
ingress VIP `10.0.0.240`, the DNS VIP `10.0.0.243` and anything that moves later, and the range is
private. An address missing here goes out through Mullvad and fails with a **timeout**, not a DNS
error.

> **Do not use `10.0.0.0/24` on a client that is itself on the home LAN.** `wg-quick` installs that
> route at metric 0, which beats the connected route on the network card (metric about 100). Every
> LAN destination, the gateway `10.0.0.1` included, then goes out to the WireGuard endpoint and
> back. On a LAN client, bring the tunnel down, or list single hosts:
> `AllowedIPs = 10.0.0.240/32, 10.0.0.243/32, 10.8.0.0/24`.

### A3. DNS: pick one

The hosts file keeps general DNS on Mullvad.

- **Hosts file, any OS (use this while Mullvad is on).** Delete the `DNS =` line. Add these lines to the OS hosts file
  (`/etc/hosts`, or `C:\Windows\System32\drivers\etc\hosts`). Every service is on the one ingress
  VIP:
  ```
  10.0.0.240 auth.local.daniel-hunter.com    # REQUIRED (login redirect)
  10.0.0.240 homepage.local.daniel-hunter.com
  10.0.0.240 jellyfin.local.daniel-hunter.com
  # ...add the services you actually use
  ```
  A hosts file has no wildcards, so list each name you use. A name you forget goes to Mullvad's
  resolver, which returns no `10.0.0.x` answer, and the browser shows **"Server not found."** A new
  service that fails this way is not an outage: check the file first.
- **Split DNS on Linux, only while Mullvad is off.** Keep `DNS = 10.0.0.243, local.daniel-hunter.com`.
  Mullvad rejects DNS to every resolver but its own (A6), so with Mullvad on no `.local` name
  resolves this way.

### A4. Import and run

- Import the edited `.conf` into the standard **WireGuard** app, not the Mullvad app, as a separate
  tunnel.
- In the **Mullvad** app, turn on **Settings → VPN settings → Local network sharing**. Otherwise
  the kill switch stops the tunnel from reaching `10.0.0.0/24`.
- Turn the WireGuard tunnel on with Mullvad still connected.

### A5. Verify

- `wg show` lists both interfaces, and the homelab one shows a recent handshake.
- `curl -I https://homepage.local.daniel-hunter.com` returns `200` or `302` (the sign-in redirect),
  **not** `403`.
- `curl -I https://auth.local.daniel-hunter.com` returns `200`. This passes only if `10.0.0.240`
  both resolves and routes, so it catches a stale hosts file or a wrong `AllowedIPs`.
- `https://am.i.mullvad.net` still shows a **Mullvad** exit.
- Browse the dashboard hard: no 403.

**"Server not found"** means DNS (A3). A **timeout** means routing (A2).
`dig +short <name> @10.0.0.243` from the client separates them: an answer means Pi-hole is fine and
the fault is on the client.

### A6. If Mullvad's firewall blocks it

Some Mullvad builds drop a second tunnel's traffic even with local network sharing on. If `.local`
fails while Mullvad is up, check that setting and test with lockdown mode off. If it still fails,
turn one VPN off at a time, as in Part B.

**Mullvad rejects port 53 to every resolver but its own, and local network sharing does not change
that.** The sharing rule sits *below* the DNS reject, and nftables stops at the first match that
ends evaluation. From a real ruleset (`sudo nft list ruleset`), in order:

```
oif "wg0-mullvad" udp dport 53 ip daddr 10.64.0.1 accept   # Mullvad's own resolver only
oif "wg0-mullvad" tcp dport 53 ip daddr 10.64.0.1 accept
udp dport 53 reject                                        # everything else
tcp dport 53 reject with tcp reset                         # -> "connection refused"
oif "wg0-mullvad" accept
ip daddr 10.0.0.0/8 accept                                 # local network sharing, too late
```

So HTTP to `10.0.0.240` reaches the `10.0.0.0/8` accept and works, while DNS to `10.0.0.243` is
rejected two rules earlier. The resolver looks dead while every other port on the same host answers.

To identify it, **probe port 53 on a host the homelab does not control**, the ISP gateway:

```bash
dig +short +time=3 @10.0.0.1 example.com     # refused too? → it's local, not the homelab
dig +short +time=3 @10.0.0.243 jellyfin.local.daniel-hunter.com
```

If *both* refuse, the fault is on the client, because no homelab setting can make `10.0.0.1`
refuse. `connection refused` rather than a timeout confirms it: the client's own packet filter
sends that reset. Check with `sudo nft list ruleset | grep -B2 -A2 'dport 53'`, then disconnect
Mullvad and run `dig` again.

Then pick one:

1. **Turn Mullvad off** while you use the homelab. Pi-hole resolves everything with no setup. This
   is the simplest, and what a phone does.
2. **Use the hosts file** for the few names you always need. It works with Mullvad up, because a
   hosts entry sends no DNS query. It costs a line per service (A3).
3. **Set `10.0.0.243` as Mullvad's custom DNS.** It works, but **avoid it**: all DNS then leaves
   from your home address while HTTP leaves through Mullvad, which links the two.

**On the home LAN, do not run the tunnel.** The VIPs are reachable there, and the tunnel brings the
routing problem in A2. Part A is for remote access.

---

## Part B — Mobile: one VPN at a time

iOS and Android allow one active VPN, so you switch between Mullvad and WireGuard.

1. In `wg-easy.local.daniel-hunter.com`, create a `phone` client and scan its QR code into the
   WireGuard app. It already carries `DNS = 10.0.0.243` and a full-tunnel
   `AllowedIPs = 0.0.0.0/0`. **Leave both as they are.**
2. Keep Mullvad on day to day. When you need the homelab, turn Mullvad **off** and WireGuard **on**.
3. While WireGuard is on, your traffic leaves from home, not through Mullvad. Switch back when you
   finish.

---

## Server-side networking

wg-easy runs in the cluster on daniel-box, and the router forwards `51820/udp` to it. A service that
times out over WireGuard is almost always a client's `AllowedIPs` (A2).

No service reads a VPN device's own address. A device on the main VPN arrives with the `wg-easy`
pod's address, and a device on the Pi's VPN with daniel-pi0's LAN address. Only SSH to daniel-pi0
itself, over its own VPN, shows an address from `wg_client_subnet`.

## The Pi's backup VPN

`daniel-pi0` runs the backup VPN with the kernel's own WireGuard, with no container and no web page
([daniel-pi0 Runs WireGuard Without Docker](../adr/0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md)).
`homelab-wireguard.service` starts `wg0` at boot. The Pi renders its config from two secrets,
`pi_wireguard_private_key` and `pi_wireguard_peers`, and `hosts/components/pi-wireguard/` holds the
rest.

### Check that it runs

On the Pi, `sudo /usr/lib/homelab/pi-wireguard-check` compares the config with the running
interface. It prints `differ` for each field that differs, nothing when all match, and never a
value. A timer runs it every 5 minutes, and `CheckFailed` for check `pi-wireguard` fires when a run
fails.

### Add a device

Run this on daniel-box in your own terminal, from a worktree of this repo. **Never run it from a
Claude session**, because the QR code holds the device's private key.

```bash
ssh daniel-pi0 'sudo /usr/lib/homelab/pi-wireguard-device add tablet' | uv run python scripts/secrets_mgmt/secret.py set pi_wireguard_peers
```

It draws a QR code for the WireGuard app and rewrites the encrypted device list. Nothing stores
the code, so scan it before you close the terminal. Then land the changed file under
`secrets/values/`. The device connects once the Pi has installed the new package, and the restart
drops the other devices for a few seconds.

The new config sends LAN traffic alone through the tunnel. Its DNS server is `1.1.1.1`, because
Pi-hole runs on the cluster and this VPN is for when the cluster is down. Public DNS holds the
`.local` names too. While connected, the device gets no ad blocking from Pi-hole.

### Remove a device

`pi-wireguard-device list` prints each device's name and address. To remove one, run the command
above with `remove` in place of `add`, then land the changed file the same way.

`remove` also cuts the device off the running interface, so it loses its way in at once. When that
step fails, the command says the device is still connected and still prints the new list. The last
device is cut off too, but it cannot leave the list, so add its replacement first and remove it
again.

Until the Pi installs the change, its config file still names the device. A restart of the VPN or
of the Pi brings the device back, and `PiWireguardFailed` fires after 10 minutes because the
interface and the config differ.

### Prove the path from outside the LAN

A change to the port, the keys or the firewall needs this proof. It is **operator-only**.

1. Turn off Wi-Fi on a phone and connect it through the Pi's endpoint. The router forwards
   `51822/udp` to the Pi, so this is the path a remote client takes.
2. On the Pi, run `sudo wg show wg0`. The phone's peer shows a `latest handshake` of seconds ago
   and `transfer` counters above zero.
3. Open a page only the LAN reaches, such as `https://homepage.local.<domain>`.
