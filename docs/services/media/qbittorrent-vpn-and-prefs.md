# qBittorrent VPN and Settings

qBittorrent sends all its traffic through a Mullvad WireGuard tunnel, held by a `wireguard`
sidecar in the same pod. The sidecar installs firewall rules that reject traffic that does not
leave through the tunnel. Flux writes the tuned preferences into qBittorrent whenever the pod
rolls. `k8s/roles/qbittorrent/CLAUDE.md` holds the rules for editing the role.

## The netns reset

The firewall rules live in the pod's network namespace (netns), which survives a container
restart. A dropped tunnel could therefore block its own reconnection for as long as the pod
lived. `files/netns-reset.sh` clears that state at every start of the sidecar.

It first installs a gate with one atomic `iptables-restore`. The gate accepts `LAN_NETWORKS` and
rejects any other packet from qbittorrent's user that does not leave through `wg0`. Root's
packets pass, so the mod can call Mullvad's API. The mod adds its own reject rule once the tunnel
is up, and both stay.

The gate also exempts `fwmark` 51820. WireGuard wraps qbittorrent's packets in UDP that still
belongs to qbittorrent's socket. Without the exemption the tunnel looks up and the pod reads
Ready, but qbittorrent only times out (`DHT: 0 nodes`).
`test_the_gate_goes_up_before_the_stale_tunnel_comes_down` holds the exemption.

**Check a gate change by the REJECT rule's packet counter after a uid-1000 attempt**, never with
a `curl` as root, because the gate exempts root:

```bash
iptables -Z OUTPUT; s6-setuidgid abc curl …; iptables -L OUTPUT -v -n
```

## When the tunnel does not come up

- **The sidecar restarts every few minutes but reports `Completed`, not an error.** Read its log. If
  the netns reset is ever removed, delete the pod to clear the state.
- **The log shows a skipped mod or a lock timeout** instead of `Downloading` or `found in
  modcache`. Delete `/modcache/<name>.lock`, as below.
- **A network failure that only one pod has** points at that pod's own netns, not the remote
  host.

## The mod cache

The sidecar installs the Mullvad mod at every start. It uses the copy under `/modcache`, the claim
`<app>-modcache`, when that matches the pinned digest, and downloads it otherwise. So a registry
outage does not stop the tunnel. LinuxServer's
`docker-mods.v3` behaves like this:

- When the registry lookup fails, it sets `MOD_OFFLINE="true"` itself. No env var is needed.
- A cached tarball whose sha256 matches the registry's layer is applied from the cache.
- Offline with a cached tarball, it logs `OFFLINE: … found in modcache` and applies it.
- Offline without one, it logs `OFFLINE: … not found in modcache, skipping`.
- A successful download writes the tarball into `/modcache`.
- It holds `/modcache/<name>.lock` while it downloads.

A pod killed mid-download leaves the lock behind. Later starts wait on it, then skip the mod. If
no other container is using the mod, delete the lock. **Operator-only**, and nobody has run it:

```bash
sudo k3s kubectl -n homelab exec deploy/qbittorrent -c wireguard -- sh -c 'ls /modcache; rm -f /modcache/*.lock'
```

The sidecar installs the mod at its next restart, within about 5 minutes. slskd has the same
cache: use `deploy/slskd`.

## The saved tunnel address

At every start the mod asks Mullvad's API for the tunnel address of the pod's key. The mod's `curl`
does not check the HTTP status, so an error answer lands in `wg0.conf` as the address, and
`wg-quick` refuses it. Mullvad gives each key one fixed address, so
`k8s/roles/qbittorrent/files/mullvad-address.sh` saves it in `/modcache/mullvad-address` at each
good start. After a bad answer it writes the saved address into `wg0.conf`. The sidecar's log names
which of the two happened, on a line that starts with `[mullvad-address]`.

- The saved address counts only for the key it was saved with, so a rotated key never gets it.
- With nothing saved for the key, the tunnel start fails, and the startup probe restarts the
  sidecar about 5 minutes later. The gate holds meanwhile.
- If Mullvad has dropped the key itself, the saved address brings up a tunnel that passes no
  traffic. Nothing leaks. The liveness probe restarts the sidecar, which asks the API again.

## How the preferences are applied

`k8s/roles/qbittorrent/files/desired_prefs.py:DESIRED` holds the values. Flux applies them
through the prefs Job (`k8s/roles/qbittorrent/builder.py:prefs_job`) in `qbittorrent-verify`, on
every revision that rolls the pod. Nothing reports a preference you change by hand between rolls.

The Jobs run only once the `qbittorrent` Kustomization reads Ready. A check such as `kubectl wait
--for=condition=Available` returns at once during a roll, because the old pod satisfies it.

To read the live preferences between rolls, run `probe.py qbit app/preferences` and compare them
with `DESIRED`. It needs no password.

After a volume restore that no roll follows, the old preferences stay, the seeding rules included.
Delete the finished `qbittorrent-prefs` Job once, and Flux runs it again at its next reconcile.
`kubectl -n homelab get jobs` gives its name. The delete is **operator-only**:

```bash
sudo k3s kubectl -n homelab delete job <the qbittorrent-prefs Job>
```

- **No login is retried**, because `web_ui_max_auth_fail_count` is 5.
- **The Jobs log in with `qbittorrent_username` and `qbittorrent_password`.** No other
  workload renders the two. Both reach the pods as one
  value, `QBT_CREDENTIALS`, from the `qbittorrent-webui-login` Secret. A key whose whole value is
  one secret would be a standalone Flux placeholder, which Flux types by its text
  (`docs/deploy/homelab-render.md`, *The standalone-value guard*).

**Why the values are so high.** Mullvad forwards no ports, so the client can only pair with peers
it dials itself. Each raised limit makes it dial faster and wider. `desired_prefs.py` has the
reason for each setting.

## Why it works this way

- **2026-08-16.** One failed mod download left the old firewall rules blocking every retry: 9
  hours down and 107 restarts. The mod cache and, later, the netns reset come from it.
- **2026-09-13.** The same deadlock ran for 3.5 days and 1005 restarts. It holds twice over: the
  Mullvad API call routes into the dead `wg0`, and a successful call still fails on LAN routes
  that already exist.
- **2026-09-17.** The first deploy of the gate blocked WireGuard's own packets. The test before
  it never sent qbittorrent's traffic through a live tunnel, so the `fwmark` exemption followed.
- **2026-11-13.** Mullvad refused a key, and LinuxServer's script then deleted the pod's default
  route, which outlives a restart. The reset saves and restores the route. The cause rests on
  that script's source, not on a look inside a stuck sidecar.
- **2026-12-25.** A daily drift check of the preferences was removed: it paged nobody and had
  found nothing.
