# qbittorrent — torrent client behind a WireGuard sidecar

qBittorrent with a `wireguard` sidecar that tunnels all egress through Mullvad. The sidecar
comes from the shared `scripts/renderer/builders/wireguard.py:sidecar`, so a change to it
reaches every pod that tunnels through Mullvad.

This file holds the rules; `docs/services/media/qbittorrent-vpn-and-prefs.md` says how the netns gate, the
modcache and the prefs Job work, and lists the outages behind them.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=qbittorrent` gates the rollout
- **Images:** `ghcr.io/danielh2018/qbittorrent` (built here), `lscr.io/linuxserver/wireguard`
  (`k8s_wireguard_image`)
- **Route:** `qbittorrent.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `qbittorrent-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local)), `qbittorrent-modcache` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

## Don't debug a login by retrying it: five failed logins lock the client out

qBittorrent 5.2.3 answers a successful `POST /api/v2/auth/login` with **HTTP 204 and an empty
body**, where older builds answered `200 "Ok."` — so a client checking for that string rejects a
login that succeeded. Check for the `QBT_SID` cookie instead, as
`k8s/roles/qbittorrent/files/qbittorrent_job.py:SESSION_COOKIE` does; a bad password sets none.
`web_ui_max_auth_fail_count` is 5, so don't debug a login by retrying it.

## Read live state with `probe.py qbit`, which sends a bearer key and never logs in

To read torrents, preferences or transfer state, run `probe.py qbit <api-path>`, for example
`probe.py qbit 'torrents/info?category=lidarr' --json` or `probe.py qbit app/preferences`. It sends
SOPS `qbittorrent_api_key` as a bearer header and never logs in, so it cannot trip the lockout
(`scripts/diagnostics/probe_lib/qbit.py`). The key has full WebUI rights. The probe sends only GET,
which qBittorrent 5 refuses for any endpoint that changes state. Only one key exists at a
time, so regenerating it in the WebUI breaks the probe until SOPS holds the new one.

## A VPN kill-switch outlives the container it fenced

The mod's iptables rules live in the **pod's** network namespace, which survives a container
restart, and the sidecar's own mod fetch and Mullvad API call route through the dead `wg0` they
fence — so a dropped tunnel sustains itself until someone deletes the pod (for as long as 3.5 days) unless the reset below runs. It presents as a restart loop rather
than an error, because the init container exits **0**. The netns reset below clears it without a
human
(`tests/services/media/test_qbittorrent_sidecar_resets_the_netns.py::test_the_sidecar_runs_the_reset_before_init_and_keeps_init_as_pid_1`),
and `delete pod` is the escape hatch if that reset is ever removed.

## The sidecar resets the netns on every start: the gate goes up before the tunnel comes down

`files/netns-reset.sh` is the wireguard container's entrypoint wrapper, mounted from the
`qbittorrent-netns-reset` ConfigMap and running before the image's s6 init. It clears the wg0 link,
wg-quick's policy rules and LAN routes, the OUTPUT chain and the raw/mangle tables, and it restores
the pod's default route.

- **The gate goes up before the tunnel comes down, and that order is the privacy argument.** Its
  first act is one atomic `iptables-restore` installing the uid-owner REJECT, and **a failed restore
  exits 1 and touches nothing** — a deadlock, never a leak.
- **The gate exempts fwmark 51820, and must.** WireGuard's carrier packets still belong to
  qbittorrent's socket, so a gate without that exemption leaves a Ready pod at `DHT: 0 nodes`.
  `tests/services/media/test_qbittorrent_sidecar_resets_the_netns.py` holds it.
- **A failed tunnel start deletes the pod's default route, and the reset puts it back.** LSIO's
  `svc-wireguard` runs `ip route del default` when `wg-quick up` fails, such as on Mullvad's
  `KEY_LIMIT_REACHED`. Every later start then has no route to CoreDNS or Mullvad until a pod delete.
  The reset stashes the route in routing table 51819 and re-adds it from there. The table
  sits below 51820 because wg-quick counts its own table and fwmark up from 51820.
- **A SIGKILLed tunnel leaves the pod's resolv.conf at Mullvad's resolver, and the reset puts the
  kubelet's back.** The kubelet bind-mounts one resolv.conf into every container of the pod, and
  only LSIO's graceful finish script removes wg-quick's `resolvconf -a wg0` entry. A start that
  finds no openresolv signature saves the file to `/config/.netns-reset-resolv.conf`. A start
  that finds the signature writes that copy back.
  `tests/services/network/test_netns_reset_restores_resolv_conf.py` holds it.
- **The reset does not fetch the mod or bring the tunnel up.** A start whose API call still fails
  restarts every ~5 minutes on the startup probe, gate holding.
- **An error answer from Mullvad does not stop the tunnel.** The mod writes any answer into
  `wg0.conf` as the address. `files/mullvad-address.sh` runs from `/custom-cont-init.d`, between
  the mod and wg-quick. It saves each good address on the modcache claim, with the public key it
  belongs to, and puts the saved one back after a bad answer. It touches no route or firewall
  rule. `tests/services/media/test_mullvad_address_fallback.py` holds it.

## How the role deploys: Flux applies it, and the Mullvad account arrives as an encrypted file

- **What "state coupled outside the volume" means:** a snapshot revert of `qbittorrent-config`
  cannot undo what the tracker and the `/data/torrents` tree already saw. `media-data` is the
  shared claim — mounted here, owned elsewhere.
- `k8s_autodeploy: false` stops Renovate's automerge of a pin bump.
- **The Mullvad account reaches the pod without a placeholder.** `mullvad_account` is all
  digits, which no Flux placeholder can carry as a string. `render_sops_manifests` therefore
  lists `mullvad-account-secret.yaml`, the bundle carries the account as an encrypted file, and
  the `qbittorrent` Kustomization renders `decryption`.
- **The qbittorrent container's root filesystem is read-only, and the image sets abc's uid.**
  On a read-only root the LinuxServer init skips the `usermod` that applies `PUID`. The
  torrents tree on `media-data` is owned by the estate uid with mode 2775 or 2755, so
  qBittorrent must run as that uid to write a download. `templates/Dockerfile.j2` therefore
  sets abc's uid and gid from the estate's `puid` and `pgid` at build time.
  The sidecar's egress gate fences the `PUID` env, which names the same uid. Changing
  either in the estate takes an image rebuild, which a content-tag change triggers. `/run` is
  a Memory emptyDir and `/tmp` a disk emptyDir; upstream's init and qBittorrent write nothing
  else outside `/config` and the torrents mount.
  `tests/services/apps/test_arr_apps_run_read_only.py` holds both halves. The LSIO base pin
  lives in the Dockerfile's `FROM`, so a base bump is a Renovate PR on that file.
- **The wireguard sidecar's root filesystem stays writable**
  (`scripts/renderer/builders/wireguard.py:sidecar`). The base image's `/docker-mods` stage
  finds `/` mounted read-only and skips every `DOCKER_MODS` entry, Mullvad's included, so
  wg0 and the kill-switch never come up and the startup probe never passes. No emptyDir
  set fixes it, because the installer copies the mod's tree over `/`.

## The modcache, and the lock file it can leave behind

The shared sidecar, `scripts/renderer/builders/wireguard.py:sidecar`, mounts the claim
`<app>-modcache` at `/modcache`, so the mod cache outlives each pod. No other container of the pod
may write a volume the sidecar mounts
(`tests/k8s/rendered_properties/_volume_property_rows.py:the-tunnel-sidecar-shares-no-writable-volume`). `docker-mods.v3` falls
back to a cached tarball when the registry lookup fails. **A cold cache still fetches over
the network** — survivable, not impossible. The cache file's name holds the mod's pinned digest
(`k8s_wireguard_mod` in `k8s/vars.yml`), so the first start after that digest changes is a cold one.

Its one failure mode: a pod killed mid-download leaves `/modcache/<name>.lock` behind, and later
starts **wait on it and then skip the mod** — *the same symptom as the outage this cache prevents*.
The verify Job warns rather than fails on a lock, which is legitimate mid-download
(`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_a_modcache_lock_beside_a_tarball_warns_and_passes`). If the sidecar
logs a skip or a lock timeout rather than `Downloading` or `found in modcache`, delete the lock file with
the command in `docs/services/media/qbittorrent-vpn-and-prefs.md`, *The mod cache*.

## Throughput settings live on the PVC, not in this role

Of qBittorrent's own settings, the role sets only `WEBUI_PORT` and `TORRENTING_PORT`
(`k8s/roles/qbittorrent/builder.py:deployment`), beside the LinuxServer user
env. No throughput setting reaches the container from the role. Connection limits and hashing
threads live in `qBittorrent.conf` on the `qbittorrent-config`
PVC, so **a WebUI change to any of them is live state no render reproduces and a volume restore
silently reverts.**

`k8s/roles/qbittorrent/files/desired_prefs.py:DESIRED` is the repo-side source of truth for the
settings tuned for throughput. The prefs Job compares before writing
(`k8s/roles/qbittorrent/files/qbittorrent_job.py:apply_prefs`), sends only the keys that differ,
and reads back to prove the write, so a second run reports "nothing to do".

**`DESIRED` also holds the excluded-file-name list, which is not a throughput setting.**
qBittorrent marks a file matching `*.exe`, `*.7z`, `*.iso` or another pattern in
`k8s/roles/qbittorrent/files/desired_prefs.py:EXCLUDED_FILE_NAMES` "do not
download" when a torrent is added. A fake episode that is only such a file then
downloads and seeds nothing. Sonarr refuses an archive as a user-rejected extension
(`userRejectedExtensions` in `k8s/roles/configarr/templates/config/config.yml.j2`), and
autofix-bridge blocklists the release and searches again. A fake that no program removes pages
as `ArrQueueNeedsReview`. RAR volumes are on the list too, because nothing in this
stack unpacks them, so a RAR release cannot be imported anyway
(`k8s/roles/qbittorrent/tests/test_desired_prefs.py::test_excluded_file_names_skip_fakes_and_keep_real_releases`). The comment above the keys in
`desired_prefs.py` has the observed fake shapes.

**`DESIRED` keeps a dead swarm from holding a download slot, which takes two keys.** qBittorrent
downloads at most `max_active_downloads` torrents at once. With `dont_count_slow_torrents` set, a
torrent below the `slow_torrent_*` rates for the inactive timer stops counting against that cap.
`max_active_torrents` is libtorrent's `active_limit`, and that cap counts slow torrents too. So it
sits well above `max_active_downloads`, and a queued torrent can start beside the dead ones
(`k8s/roles/qbittorrent/tests/test_desired_prefs.py::test_a_dead_swarm_does_not_hold_a_download_slot`).
With both caps equal, music torrents with no peers hold every slot while the rest wait behind them.
`DESIRED` pins the slow-rate thresholds and the timer too. A dead torrent still never
completes: removing it with blocklist in Lidarr is what gets a different release searched.

**`DESIRED` pins the no-seeding policy.** Almost every indexer is public, so a finished torrent
stops at ratio 0 with no upload slots. Two indexers need an account
(`k8s/roles/qbittorrent/files/desired_prefs.py:DECIDED: no seeding`). Seeding to a ratio
would also make qui's cross-seed useful; change both keys and this paragraph together.

**Flux applies `DESIRED` on every revision that rolls the pod.** The prefs Job in
`qbittorrent-verify` (below) runs the apply once the `qbittorrent` Kustomization reads Ready, so a
changed value in `DESIRED` goes live on the next roll without a human
(`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_a_change_that_rolls_the_pod_renames_both_jobs`).
The Job starts after the sidecar's five-minute startupProbe window
(`scripts/renderer/builders/wireguard.py:sidecar`). A volume restore that no roll follows leaves
the old preferences, the seeding rules included, until the finished `qbittorrent-prefs` Job is
deleted so that Flux runs it again. The docs page has the step.

**Nothing reports a preference changed by hand.** It stays until the next revision that rolls the
pod, when the prefs Job writes `DESIRED` again. To read drift before that, run
`probe.py qbit app/preferences` and compare.

## The Flux Jobs of `builder.py:verify`

The builder writes two Jobs into `qbittorrent-verify`
(`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_qbittorrents_fence_admits_both_job_pods_on_the_webui_port`).
Both run
`k8s/roles/qbittorrent/files/qbittorrent_job.py` with no `pods/exec` grant
(`k8s/roles/qbittorrent/builder.py:verify`):

- **`verify_job` runs the verify checks.** The Job dials the WebUI from the pod CIDR
  (`k8s/roles/qbittorrent/files/qbittorrent_job.py:reach`),
  lists the mod cache through its own read-only mount of the sidecar's cache claim
  (`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_the_verify_job_mounts_the_claim_the_sidecar_caches_the_mod_on`), and
  compares qBittorrent's `last_external_address_v4` with its own egress address
  (`k8s/roles/qbittorrent/files/qbittorrent_job.py:tunnel`). The script's
  docstring maps each proof to its Job form.
- **`prefs_job` runs the prefs apply on every revision that rolls the pod.** The sidecar's
  startup window has passed by then, because `<tag>-verify` starts once the tag is Ready. It
  reruns safely: a second run writes nothing
  (`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_a_second_apply_writes_nothing`).
- **Their pods carry the two caller labels the fence admits**, `qbittorrent-reach-probe` and
  `qbittorrent-prefs`, never `app: qbittorrent`, which the WebUI Services select
  (`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_qbittorrents_fence_admits_both_job_pods_on_the_webui_port`).
- **The login reaches both from the `qbittorrent-webui-login` Secret** as one two-line value,
  `QBT_CREDENTIALS` (`k8s/roles/qbittorrent/builder.py:webui_login_secret` says why it is not a
  key each).
- **The script imports the values from `k8s/roles/qbittorrent/files/desired_prefs.py:DESIRED`.**
  `tests/test_qbittorrent_job.py`
  runs each check against a stand-in WebUI. The Job census reads the directory in
  `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row`.
- **The Job proves two assumptions, and each fails closed.** A PUID-1000 pod lists
  the sidecar's mod cache through a second read-only mount of the ReadWriteOnce claim, and
  qBittorrent reports a non-empty `last_external_address_v4` within 120 seconds
  (`k8s/roles/qbittorrent/files/qbittorrent_job.py:EXTERNAL_WAIT_SECONDS`). If either is
  wrong, `qbittorrent-verify` fails and holds the revision
  (`k8s/roles/qbittorrent/tests/test_qbittorrent_job.py::test_no_external_address_within_the_wait_fails_the_tunnel_check`).
