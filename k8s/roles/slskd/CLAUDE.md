# slskd — Soulseek downloads for Lidarr, behind its own Mullvad tunnel

slskd is the Soulseek client. Soularr, a second container in its pod, reads Lidarr's wanted
albums every 30 minutes (`k8s/roles/slskd/defaults/main.yml:slskd_k8s_soularr_interval`),
searches and downloads them through slskd into `torrents/slskd`
(`k8s/roles/slskd/defaults/main.yml:slskd_k8s_downloads_dir`), and asks Lidarr to import them
into `media/music`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=slskd` gates the rollout
- **Images:** `slskd/slskd` (`slskd_k8s_image`), `ghcr.io/mrusse/soularr`
  (`slskd_k8s_soularr_image`), `lscr.io/linuxserver/wireguard` (`k8s_wireguard_image`)
- **Route:** `slskd.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `slskd-config` (no backup (StorageClass longhorn-nobackup)), `media-data` (not
  Longhorn (media-local)), `slskd-modcache` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

- **slskd shares nothing.** The operator ruled it on 2026-12-24. The pod names no shared
  directory and mounts no library path, so `torrents/slskd` is all it reaches of the media
  volume.
  - **It stays off Soulseek's distributed network** (`SLSKD_SLSK_NO_DNET`), which delivers
    and relays strangers' searches. Its own searches do not need it.
  - **The cost:** some Soulseek users refuse an account that shares nothing, so an album only
    they hold fails to download.
  - **A saved share list does not outlive its options.** At each start slskd restores its last
    scan from the `slskd-config` claim, then compares that scan's share options with the live
    ones. A difference forces a rescan. With no shared directory that scan logs
    `no shares configured`, drops every saved row and overwrites the saved list with an empty
    one (`ShareService.InitializeAsync` in slskd 0.26.2).
  - **The way back:** revert the commit that closed #13388, and set `SLSKD_SHARE_CACHE_RETENTION`
    (minutes, at least 60) on the slskd container in the same PR. slskd never rescans on a
    timer without it: every start restores the last scan, so the list misses each album added
    since. The account offered 12 of about 1,511 files that way. Remove `SLSKD_SLSK_NO_DNET`
    in that PR too, or no search reaches the shares.
- **The tunnel is the shared `scripts/renderer/builders/wireguard.py:sidecar`**, qbittorrent's
  sidecar, with a Mullvad device of its own (`slskd_wireguard_private_key`) on the same account.
  qbittorrent's `CLAUDE.md` has its traps: the kill-switch that outlives a container, the netns
  reset, the modcache lock. The netns reset script is qbittorrent's, read across roles, and so
  is the account Secret `qbittorrent-mullvad-account`.
- **slskd and Soularr run as the sidecar's PUID**, because `netns-reset.sh` fences only that uid
  off `eth0` while the tunnel is down. A container added here at another uid could leak.
- **slskd and Soularr mount `torrents/slskd` alone from the shared volume, and nothing the sidecar
  mounts.** ENFORCED:
  `tests/k8s/rendered_properties/_volume_property_rows.py:slskd-writes-only-its-own-folder-on-the-media-volume`
  and `the-tunnel-sidecar-shares-no-writable-volume` beside it. The unfinished files sit in a dot
  folder on that same mount, so finishing one is a rename, and slskd's clean-up of finished files
  skips a hidden folder.
- **slskd and Soularr run on a read-only root.** slskd writes its database and
  logs under `/app`, the `slskd-config` claim. Its single-file .NET bundle extracts native
  libraries into `/.net`, the image's `DOTNET_BUNDLE_EXTRACT_BASE_DIR`, so `/.net` and `/tmp`
  are emptyDirs (`k8s/roles/slskd/builder.py:deployment`). Soularr writes its state under
  `/data`, an emptyDir, and moves files only inside `torrents/`. A path a new image version
  writes outside these needs its own emptyDir.
- **slskd runs with web auth off.** Authelia gates the UI. Soularr reaches the API over
  localhost with a placeholder key, which slskd's passthrough scheme accepts. Turning auth on
  breaks Soularr until it gets a real key. Homepage shows no slskd tile, so the entry carries
  no `homepage_widget`, and traefik is the pod's only caller.
- **Soularr, not Tubifarry**, by the operator's ruling of 2026-12-25. Tubifarry is a plugin that
  installs inside Lidarr from its System, Plugins page, and nobody has tested it on this Lidarr.
- **slskd deletes a finished search after a day**
  (`k8s/roles/slskd/defaults/main.yml:slskd_k8s_search_retention_minutes`). slskd keeps
  searches forever by default, and each one stores every file every peer returned, so Soularr's
  searching fills `slskd-config` within days. A full claim fails every search with SQLite's
  "database or disk is full", which Soularr logs as an HTTP 500. The key has no environment variable,
  so it reaches slskd in the `slskd-options` ConfigMap at `SLSKD_CONFIG`. Deleting rows does
  not shrink the SQLite file, so a database that filled the claim once keeps its size.
- **slskd can hang mid-disconnect.** Its server connection then reads `Disconnecting` in
  `/api/v0/server` and never reconnects. Every search returns 409, so Soularr logs a
  `Traceback` per search and trips `WorkloadLogErrors`. The liveness probe restarts slskd after
  5 minutes in that state (`tests/services/media/test_slskd_liveness.py`). It ignores a plain
  logged-out state, which slskd's own reconnect backoff handles.
- **Soularr searches for the artist and the title together** (`album_prepend_artist`). slskd
  stops a search at 100 responses, and a title-only query for a generic title such as *BEST
  ONE* or *Again* fills those with other albums. `search_blacklist` strips `Various Artists`
  back out of a compilation's query, because Soulseek folders name it `VA`. Soularr also
  searches cutoff-unmet albums (`search_source = all`), since Lidarr runs no backlog search
  of its own.
- **Soulseek returns nothing for some artists.** Its server sends clients a list of excluded
  search phrases, and peers drop matching results. A Beatles or Gorillaz album returns zero
  results on every search, so only the torrent path can find it.
- **An album nobody shares whole stays missing until the operator gets it by hand.** The
  operator accepted that on 2026-12-23, when the sidecar that fetched single tracks was
  removed.
- **slskd deletes its own old downloads.** Every 30 minutes, and at start-up, it deletes each file
  under `torrents/slskd`, and each unfinished one under `torrents/slskd/.incomplete`, last written
  more than `k8s/roles/slskd/defaults/main.yml:slskd_k8s_download_retention_minutes` ago. The age
  is the file's modification time, so a move into `failed_imports` does not restart it. An
  imported track is a second hardlink under `media/music`, outside both directories, and stays.
  slskd leaves the emptied folders behind. It logs each clean-up at Debug, so the pod's log shows
  none.
- **slskd drops a finished transfer's record after
  `k8s/roles/slskd/defaults/main.yml:slskd_k8s_transfer_retention_minutes`.** Soularr does not
  clear them, so this setting alone bounds the transfer history on `slskd-config`.
- **`k8s_autodeploy: false`**, as qbittorrent's: a bump that breaks the tunnel gate fails the
  first revision and sets `DEPLOY_HOLD` for the fleet.

## Editing

- Manifests: `k8s/roles/slskd/builder.py`. Soularr's `config.ini` is
  `k8s/roles/slskd/templates/config/soularr.ini.j2`, shipped in the `slskd-soularr` Secret
  (`k8s/roles/slskd/builder.py:soularr_secret`) because it carries Lidarr's API key.
  Soularr mounts it through a subPath, which never sees an update; the restart
  `scripts/renderer/renderer_lib/restart.py:restart_values` stamps for a mounted Secret is what
  picks a change up.
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  and `scripts/renderer/builders/edge.py:default_ingressroutes` renders no public name from it
  whatever `k8s_public_route` says. The operator ruled it: WireGuard
  covers remote use.
- Pins, Soularr's interval and file types: `k8s/roles/slskd/defaults/main.yml`.
