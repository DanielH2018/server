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
  (`slskd_k8s_soularr_image`), `python` (`k8s_python_image`), `lscr.io/linuxserver/wireguard`
  (`k8s_wireguard_image`)
- **Route:** `slskd.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `slskd-config` (no backup (StorageClass longhorn-nobackup)), `media-data` (not
  Longhorn (media-local))
<!-- /generated_from -->

- **Sharing has one switch:** `slskd_k8s_share_library` in `defaults/main.yml`. `true` shares
  `media/music` read-only at `/music`; `false` shares and mounts nothing of the library. A PR
  that flips it restarts the pod with the new share
  (`tests/services/media/test_slskd_share_switch.py`).
- **The tunnel is the shared `scripts/renderer/builders/wireguard.py:sidecar`**, qbittorrent's
  sidecar, with a Mullvad device of its own (`slskd_wireguard_private_key`) on the same account.
  qbittorrent's `CLAUDE.md` has its traps: the kill-switch that outlives a container, the netns
  reset, the modcache lock. The netns reset script is qbittorrent's, read across roles, and so
  is the account Secret `qbittorrent-mullvad-account`: `cluster-vars.source` files a SOPS key
  under one manifest only, so `mullvad_account` cannot ship in a second one.
- **slskd and Soularr run as the sidecar's PUID**, because `netns-reset.sh` fences only that uid
  off `eth0` while the tunnel is down. A container added here at another uid could leak.
- **slskd, Soularr and track-fetch run on a read-only root.** slskd writes its database and
  logs under `/app`, the `slskd-config` claim. Its single-file .NET bundle extracts native
  libraries into `/.net`, the image's `DOTNET_BUNDLE_EXTRACT_BASE_DIR`, so `/.net` and `/tmp`
  are emptyDirs (`k8s/roles/slskd/builder.py:deployment`). Soularr writes its state under
  `/data`, an emptyDir, and moves files only inside `torrents/`. A path a new image version
  writes outside these needs its own emptyDir.
- **slskd runs with web auth off.** Authelia gates the UI. Soularr reaches the API over
  localhost with a placeholder key, which slskd's passthrough scheme accepts. Turning auth on
  breaks Soularr until it gets a real key. Homepage shows no slskd tile, so the entry carries
  no `homepage_widget`, and traefik is the pod's only caller.
- **Why Soularr and not Tubifarry.** Tubifarry 2.3.1 builds against Lidarr 3.2, which is
  nightly-only, and Lidarr cannot return from nightly to stable without a database restore
  without a database restore. Revisit once a stable Lidarr 3.2 ships.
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
- **The track-fetch sidecar fetches a stuck album one track at a time**
  (`k8s/roles/slskd/files/track_fetch.py`). A missing album that Soularr and Lidarr have not
  found within `STUCK_DAYS` of its first being seen is stuck, typically a compilation or box
  set no one shares whole. The sidecar searches slskd for its missing tracks one per search,
  downloads a file whose length matches the track's and whose name carries the whole title,
  and imports it onto that one track. A title must fill a whole piece of the file name between
  separators, so "Honey" never matches "Milk n' Honey". A bracketed note that names a version,
  such as "(live)", "(remix)" or "(a cappella)", must match on both sides, and a file in a live
  or covers album's folder never stands in for a studio track
  (`k8s/roles/slskd/files/track_titles.py:title_key`). Lidarr's tracks carry no per-track
  artist, so a compilation's track is matched on title and length alone. The album stays wanted until it is complete. slskd
  drops a finished transfer's record after `slskd_k8s_transfer_retention_minutes`, so the
  sidecar watches for the file on disk, not for the transfer. Its state file is `track-fetch.json` at the root of `slskd-config`.
- **`k8s_autodeploy: false`**, as qbittorrent's: a bump that breaks the tunnel gate fails the
  first revision and sets `DEPLOY_HOLD` for the fleet.

## Autonomous-role contract for track-fetch

The sidecar downloads files, imports them into the library and deletes old downloads with no
human in the loop.

- **Cleanup:** each cycle deletes a file under `torrents/slskd` that has one hardlink and has
  not changed for `slskd_k8s_unlinked_download_days`, then the folders that empties
  (`k8s/roles/slskd/files/downloads_dir.py:prune`). A library file is a second link, so the
  cleanup never removes one (`k8s/roles/slskd/tests/test_downloads_dir.py::test_an_old_unlinked_file_is_deleted_and_an_imported_one_is_kept`).
  It does delete a track the library has no copy of: the operator ruled 30 days is enough to
  import one by hand. `slskd_k8s_track_fetch_dry_run` stops the deletions too.
- **Scope / exclusions:** missing tracks of monitored Lidarr albums that have been missing
  for `STUCK_DAYS`, and nothing else. It **never** imports a file whose tags Lidarr matches
  to another song: when Lidarr's tag match names tracks and none is this track, shares its
  title or is the same MusicBrainz recording, it deletes the file
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_whose_tags_name_another_song_is_deleted_not_imported`).
  The recording id lets a title in another script or romanization through
  (`k8s/roles/slskd/files/track_fetch.py:tags_agree`).
  A file Lidarr matches to no track at all is imported, because Lidarr shown one file of a
  release often cannot settle on the release, and the file's name and length already matched
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_whose_tags_match_no_track_is_imported`).
  It **never** touches a track that already has a file, and it imports only onto the album's
  monitored release as it stands at import. It reads the release again before each import,
  moves the file onto that release's file-less track of the same title, and deletes the file
  when there is none
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_for_an_album_moved_to_another_release_is_imported_onto_that_release`,
  `k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_whose_track_is_gone_by_import_is_deleted_not_imported`).
- **Mode:** live. `slskd_k8s_track_fetch_dry_run` in `k8s/roles/slskd/defaults/main.yml` is
  the switch back. Dry run searches and logs each match, and downloads and imports nothing
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_dry_run_downloads_and_imports_nothing`).
- **Authoritative sources:** Lidarr's `wanted/missing`, `album/<id>` and
  `track?albumReleaseId=` for what is wanted, slskd's search responses for what exists, and Lidarr's manual-import tag match
  for what a downloaded file is.
- **Abort valves:** `SEARCHES_PER_CYCLE` searches every `INTERVAL`, one track per album in
  turn, so a 382-track box set cannot take the budget. A track that finds nothing waits
  `RETRY_HOURS`, doubling up to `MAX_RETRY_DAYS`. A download slskd refuses, such as one from
  a peer who went offline, backs off its track the same way and the cycle goes on
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_download_slskd_refuses_backs_off_its_track_and_the_cycle_goes_on`).
  A disconnected slskd (HTTP 409) ends the cycle. A download that has not arrived in 6 hours is dropped.
  An arrived file whose album read answers 404 is dropped too: its album is gone from Lidarr, so
  its track backs off and the file stays for the cleanup
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_whose_album_is_gone_is_dropped_in_place_and_the_next_is_imported`).
  Any other HTTP error or a timeout from Lidarr during an import logs a `kept` line and keeps the file pending with no age limit,
  and the cycle goes on to the next file
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_a_file_lidarr_fails_on_stays_pending_and_the_next_is_imported`).
  A stuck album whose tracks Lidarr cannot list is skipped, logs a `skipped` line and takes the
  last turn, so the albums behind it are still searched
  (`k8s/roles/slskd/tests/test_track_fetch.py::test_an_album_whose_tracks_cannot_be_read_takes_the_last_turn`).
  A Lidarr that cannot be reached at all ends the cycle.
- **Required evidence:** each cycle logs one `track-fetch:` summary line, and each match,
  import and deletion logs its own line. The liveness probe restarts a loop whose heartbeat
  is an hour old.
- **Next-run review:** read the `imported` and `deleted` lines of a day's cycles. An
  `imported` line names a file Lidarr now serves as that track; spot-check a few in Navidrome.
  A run of `deleted` lines means the filename check is letting through songs Lidarr's tags
  disagree with.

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
- Pins, the share switch, Soularr's interval and file types: `k8s/roles/slskd/defaults/main.yml`.
