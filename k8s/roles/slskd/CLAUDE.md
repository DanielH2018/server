# slskd — Soulseek downloads for Lidarr, behind its own Mullvad tunnel

slskd is the Soulseek client. Soularr, a second container in its pod, reads Lidarr's wanted
albums every 5 minutes (`k8s/roles/slskd/defaults/main.yml:slskd_k8s_soularr_interval`),
searches and downloads them through slskd into `torrents/slskd`
(`k8s/roles/slskd/defaults/main.yml:slskd_k8s_downloads_dir`), and asks Lidarr to import them
into `media/music`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=slskd` gates the rollout
- **Images:** `slskd/slskd` (`slskd_k8s_image`), `ghcr.io/mrusse/soularr`
  (`slskd_k8s_soularr_image`), `lscr.io/linuxserver/wireguard` (`slskd_k8s_wireguard_image`)
- **Route:** `slskd.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `slskd-config` (no backup (StorageClass longhorn-nobackup)), `media-data` (not
  Longhorn (media-local))
<!-- /generated_from -->

- **Sharing has one switch:** `slskd_k8s_share_library` in `defaults/main.yml`. `true` shares
  `media/music` read-only at `/music`; `false` shares and mounts nothing of the library. A PR
  that flips it restarts the pod with the new share
  (`tests/services/media/test_slskd_share_switch.py`).
- **The tunnel is the shared `k8s/templates/wireguard-sidecar.yml.j2`**, qbittorrent's
  sidecar, with a Mullvad device of its own (`slskd_wireguard_private_key`) on the same account.
  qbittorrent's `CLAUDE.md` has its traps: the kill-switch that outlives a container, the netns
  reset, the modcache lock. The netns reset script is qbittorrent's, read across roles, and so
  is the account Secret `qbittorrent-mullvad-account`: `cluster-vars.source` files a SOPS key
  under one manifest only, so `mullvad_account` cannot ship in a second one.
- **slskd and Soularr run as the sidecar's PUID**, because `netns-reset.sh` fences only that uid
  off `eth0` while the tunnel is down. A container added here at another uid could leak.
- **slskd runs with web auth off.** Authelia gates the UI. Soularr reaches the API over
  localhost with a placeholder key, which slskd's passthrough scheme accepts. Turning auth on
  breaks Soularr until it gets a real key. Homepage shows no slskd tile, so the entry carries
  no `homepage_widget`, and traefik is the pod's only caller.
- **Why Soularr and not Tubifarry.** Tubifarry 2.3.1 builds against Lidarr 3.2, which is
  nightly-only, and Lidarr cannot return from nightly to stable without a database restore
  (#8192 has the evidence). Revisit once a stable Lidarr 3.2 ships.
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
  of its own. `tests/services/media/test_slskd_soularr_search.py` pins all three.
- **Soulseek returns nothing for some artists.** Its server sends clients a list of excluded
  search phrases, and peers drop matching results. A Beatles or Gorillaz album returns zero
  results on every search, so only the torrent path can find it.
- **`k8s_autodeploy: false`**, as qbittorrent's: a bump that breaks the tunnel gate fails the
  first revision and sets `DEPLOY_HOLD` for the fleet.

## Editing

- Manifests: `k8s/roles/slskd/templates/`. Soularr's `config.ini` is
  `k8s/roles/slskd/templates/config/soularr.ini.j2`, shipped in the `slskd-soularr` Secret
  (`k8s/roles/slskd/templates/secret-soularr.yaml.j2`) because it carries Lidarr's API key.
  Soularr mounts it through a subPath, which never sees an update; the restart
  `scripts/renderer/renderer_lib/restart.py:restart_values` stamps for a mounted Secret is what
  picks a change up.
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  and the shared `k8s/templates/ingressroute-default.yaml.j2` renders no public name from it
  whatever `k8s_public_route` says. The operator ruled it on 2026-11-15 (#8514): WireGuard
  covers remote use.
- Pins, the share switch, Soularr's interval and file types: `k8s/roles/slskd/defaults/main.yml`.
