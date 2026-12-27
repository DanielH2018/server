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

The sidecar downloads the Mullvad mod at every start. It keeps a copy under `/modcache`, a
`subPath` of the config claim, so a registry outage does not stop the tunnel. LinuxServer's
`docker-mods.v3` behaves like this:

- When the registry lookup fails, it sets `MOD_OFFLINE="true"` itself. No env var is needed.
- A cached tarball whose sha256 matches the registry's layer is applied from the cache.
- Offline with a cached tarball, it logs `OFFLINE: … found in modcache` and applies it.
- Offline without one, it logs `OFFLINE: … not found in modcache, skipping`.
- A successful download writes the tarball into `/modcache`.
- It holds `/modcache/<name>.lock` while it downloads.

A pod killed mid-download leaves the lock behind. Later starts wait on it, then skip the mod. If
no other container is using the mod, delete `/modcache/<name>.lock`.

## How the preferences are applied

`k8s/roles/qbittorrent/files/desired_prefs.py:DESIRED` holds the values. Flux applies them
through the prefs Job (`k8s/roles/qbittorrent/builder.py:prefs_job`) in `qbittorrent-verify`, on
every revision that rolls the pod. Nothing reports a preference you change by hand between rolls.

The Jobs run only once the `qbittorrent` Kustomization reads Ready. A check such as `kubectl wait
--for=condition=Available` returns at once during a roll, because the old pod satisfies it.

Run `apply_prefs.py` by hand after a PVC restore that no roll follows, or to read drift between
rolls. Run it from the repo root against the live pod's IP, with `--dry-run` first. It is
**operator-only**: the agent guard denies `sops -d`, `--extract` included, because the
credentials would land in the transcript. An agent hands the operator the command instead.

```bash
QBT_USERNAME=$(sops -d --extract '["qbittorrent_username"]' secrets/values/qbittorrent_username.sops.env) \
QBT_PASSWORD=$(sops -d --extract '["qbittorrent_password"]' secrets/values/qbittorrent_password.sops.env) \
QBT_URL=http://<pod-ip>:8080 \
uv run python k8s/roles/qbittorrent/files/apply_prefs.py --dry-run
```

Its exit codes are fixed: `EXIT_OK` (0), `EXIT_UNREACHABLE` (1), `EXIT_BAD_ARGS` (2) and
`EXIT_DRIFT` (3, `--dry-run` only).

- **No login is retried**, because `web_ui_max_auth_fail_count` is 5.
- **The Jobs have no SOPS key of their own.** They reuse `qbittorrent_username` and
  `qbittorrent_password`, which `homepage`'s widget also renders. Both reach the pods as one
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
