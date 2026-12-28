# lidarr — music library manager

Lidarr, the music member of the *arr stack. It finds albums through Prowlarr, downloads them
through qBittorrent, and imports them by hardlink into `/data/media/music`, which navidrome
serves read-only (`k8s/roles/navidrome/defaults/main.yml:navidrome_k8s_media_subpath`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=lidarr` gates the rollout
- **Images:** `ghcr.io/danielh2018/lidarr` (built here), `alpine` (`k8s_alpine_image`),
  `ghcr.io/onedr0p/exportarr` (`k8s_exportarr_image`)
- **Route:** `lidarr.<domain>` · `lidarr.local.<domain>`, Authelia one_factor
- **Claims:** `lidarr-config` (no backup (listed in k3s_longhorn_nobackup_volumes)),
  `media-data` (not Longhorn (media-local)), `lidarr-backups` (weekly -> B2 (default target))
<!-- /generated_from -->

- **The Lidarr pin is the v4 develop channel, and its bumps are never automerged.** The
  operator chose the pre-release to get the case-insensitive blocklist info-hash match
  (`k8s/roles/lidarr/templates/Dockerfile.j2:DECIDED: Lidarr runs the v4 develop channel`).
  LinuxServer publishes it as `develop-4.0.0.N-lsNN`. A renovate.json rule matches only that
  channel and major, so a 3.x stable or nightly tag is never offered, and a bump waits for a
  tick on the dependency dashboard. Lidarr cannot move from develop, nightly or the plugins
  branch back to an older stable without restoring its database, so a branch change is a
  decision, not an image bump. *Rolling back Lidarr* below says until when 3.x can come back.
- **The API key comes from SOPS.** `lidarr_api_key` reaches the pod through the
  `lidarr-exportarr` Secret (`k8s/roles/lidarr/defaults/main.yml:render_secrets`), and the
  `api_key_secret` argument of `scripts/renderer/builders/servarr.py:deployment` sets
  `LIDARR__AUTH__APIKEY` from it. Lidarr reads `Lidarr:Auth:ApiKey` before its own
  `config.xml`, so the key in SOPS is the key Lidarr uses, and exportarr and Prowlarr can hold
  it before Lidarr first starts.
- **The `lidarr-snapshot` Job snapshots `lidarr-config` before each revision applies**
  (`k8s/roles/lidarr/defaults/main.yml:k8s_autodeploy_snapshot_pvcs`), as radarr's does, and
  `media-data` is mounted but never reverted
  (`k8s/roles/lidarr/defaults/main.yml:k8s_autodeploy_unreverted_claims`).
- **Mounts all of `media-data` at `/data`**
  (`k8s/roles/lidarr/defaults/main.yml:lidarr_k8s_media_claim`). The root folder is
  `/data/media/music`, and
  downloads land under `/data/torrents/lidarr`, so an import is a hardlink.
- **`/config/MediaCover` is a `media-data` subPath, so the album art is never backed up**
  (`k8s/roles/lidarr/defaults/main.yml:lidarr_k8s_mediacover_dir`). The
  covers held 694 MB, the largest item in the B2 weekly bucket. The `relocate-mediacover` init
  container (`scripts/renderer/builders/workload.py:relocate_dir_init`) moves any copy still on the config claim on
  the next start. A restore therefore brings back no covers, and Lidarr downloads them again
  on its next artist refresh.
- **B2 stores Lidarr's own weekly zip, not `lidarr-config`.** Lidarr's daily Housekeeping
  ends with a `VACUUM` of `lidarr.db`, which wrote about 400 MB to the claim each day, so
  every weekly backup re-uploaded the whole database. The operator ruled on 2026-12-06 to take
  `lidarr-config` off backup (`k8s/services.yml`, `no_backup_claims`). The `lidarr-backups`
  claim (`k8s/roles/lidarr/defaults/main.yml:lidarr_k8s_backups_claim`) is mounted at
  `/config/Backups` and backed up on Saturday. Lidarr writes a zip of `lidarr.db` and
  `config.xml` there every seven days, Friday at about 13:30 UTC, and keeps 28 days of them.
  To restore, start Lidarr on an empty `lidarr-config` and use System, Backup, Restore with a
  zip from a restored `lidarr-backups`. The pre-apply snapshot above still covers a bad
  deploy.
- **The newest `lidarr.db` in B2 can be nearly eight days old.** The Saturday backup runs at
  04:30 UTC and takes Friday's zip, which is 15 hours old, and the next backup comes seven
  days later. A shorter `backupInterval` gains hours at most, because the weekly backup sets
  the rest. At one day, the 28-day retention also keeps about 28 zips of 45 MB, which
  overflows the 1 GiB claim
  (`k8s/roles/lidarr/defaults/main.yml:lidarr_k8s_backups_size`). Do not move the claim's shard
  in `k8s/services.yml` to Friday: that backup would run nine hours before the day's zip, and
  the bound would grow to two weeks. Only a daily backup of the claim, with a daily zip and a
  shorter retention, brings the bound under a week. That is the operator's decision under the
  ruling above.

## Recognition by sound stops on 2027-01-01

- **2027-01-01: AcoustID requires a user key, and Lidarr 4.0.0.5292 has no field for one**
  (announced 2026-11-19;
  [Lidarr#6191](https://github.com/Lidarr/Lidarr/issues/6191)). Recognition by sound stops until
  a build has the field and a free key is entered under Settings, Media Management. Well-tagged
  albums are not affected: Lidarr uses sound only for a new download whose tags match no album
  or match one poorly. A failed lookup is logged at debug level, so the normal log does not show
  it.

## Edit the manifest through the shared arr shape and the settings in `defaults/main.yml`

- Manifest: `k8s/roles/lidarr/builder.py`. Its Deployment is one call to
  `scripts/renderer/builders/servarr.py:deployment`, the shape radarr and sonarr
  render from too.
- The root filesystem is read-only. The `music/` tree on `media-data` is owned by the
  estate uid with mode 2755, so `templates/Dockerfile.j2` sets abc's uid to the estate's at
  build time. `k8s/roles/sonarr/CLAUDE.md` has the detail.
- **Lidarr shows no login form to a LAN client, so Authelia is the login there.**
  `scripts/renderer/builders/servarr.py:login_env` has the settings and the reason.
  The public name still asks for Lidarr's login after Authelia.
- **Lidarr answers 400 to a Host header outside its Allowed Hosts list.**
  `scripts/renderer/builders/servarr.py:allowed_hosts_env` derives the list from the Service
  names and the routes, so a caller sends one of those as Host, never an IP. The rejection is
  logged only at debug level. The probes send `Host: localhost`, which Lidarr always admits.
- The LSIO base pin is the Dockerfile's `FROM`. Renovate stance, resources and log bounds:
  `defaults/main.yml`.

## The seed Job owns the quality and release profiles, and Lidarr has no Opus tier by the operator's ruling

- **`k8s/roles/lidarr/builder.py:quality_profiles_job` declares the two quality profiles**, from `lidarr_quality_profiles` in `defaults/main.yml`, through
  `files/seed_lidarr_quality_profiles.py` at `/api/v1/qualityprofile`. It adopts Lidarr's shipped
  `Standard` (the lossy profile) and `Lossless` by name, creates one that is missing, and never
  deletes: `Any` stays. The script splits Lidarr's quality groups into single qualities, because
  `allowed` belongs to a group and `MP3-320` shares one with `AAC-320`. To read what the
  profiles hold, run `probe.py arr lidarr qualityprofile --json`.
- **The same Job declares one release profile, which refuses Dolby Atmos, E-AC3 and
  instrumental releases.** An instrumental release shares its album's title and track list, and
  Lidarr breaks a quality tie on seeders, so it can outrank the album itself.
  Lidarr's parser reads a title like `[WEB] [E AC3 Atmos 48kHz]` as `MP3-320`, so no quality
  profile can refuse it. The profile ignores `lidarr_release_ignored_terms` from
  `defaults/main.yml` for every artist and indexer. Each term is a `/pattern/i` regex that
  needs no letter or digit beside the word, because Lidarr matches a plain term as a substring
  and a plain `Atmos` would refuse Atmosphere's albums. A release profile has no name, so the
  seed marks its own with an ignored term that matches nothing
  (`k8s/roles/lidarr/files/seed_lidarr_quality_profiles.py:OWNER_TERM`). It adopts the profile
  carrying that term whatever its other terms, so rewriting every declared term updates the
  same profile, and it fails when two carry it.
- **The same Job sets the release each listed album tracks.** Lidarr counts an album missing
  until every track of its tracked release has a file, so an album tracked as a deluxe or box-set
  edition stays wanted with the album itself in the library. `lidarr_album_releases` in
  `defaults/main.yml` names each album and release by MusicBrainz id; the seed monitors that
  release and unmonitors the others
  (`k8s/roles/lidarr/tests/test_seed_lidarr_album_releases.py::test_an_album_comes_to_track_only_its_declared_release`).
  An album no longer in the library is skipped. To switch another album, add its entry; a
  release switched in the UI for a listed album is switched back on the next seed run.
- **The same Job imports the unmapped files of each listed album onto its declared release.**
  A switch leaves the old release's files unmapped, and Lidarr sets the album's
  `anyReleaseOk` false, so a rescan never maps a file tagged as a sibling edition. Lidarr
  unmaps those files on the folder rescan it queues after the switch, so a run that switched
  a release first waits for that rescan, up to
  `k8s/roles/lidarr/files/seed_lidarr_quality_profiles.py:RESCAN_WAIT`. Each run then
  reads `trackfile?unmapped=true` and scans the artist folders holding one of those files. It
  imports a file Lidarr matched to the album only onto a track of the declared release that
  has no file, by recording and then by title
  (`k8s/roles/lidarr/files/seed_lidarr_quality_profiles.py:release_imports`). The import pins
  the release with `disableReleaseSwitching`, because an unpinned import switches the album to
  the release the file's tags match and drops the records of its other files. A file that
  pairs with no empty track stays unmapped. To import one by hand, pin "Select Album Release"
  in Manual Import to the monitored release.
- **Lidarr has no Opus quality, and the lossy profile allows no Vorbis tier in its place.** The
  operator ruled to drop the "Opus 192 and above" tier, and `AAC-VBR` stands for
  the AAC tier above `AAC-256`. A Lidarr that adds Opus is an edit to `lidarr_quality_profiles`.
  `Lossless` sets `upgradeAllowed` false.
- **`Standard` takes 16-bit FLAC as a fallback, ranked below every lossy quality.** A
  profile's `fallback` list in `lidarr_quality_profiles` is allowed but moved below its lowest
  allowed quality (`k8s/roles/lidarr/files/seed_lidarr_quality_profiles.py:declared_body`),
  because Lidarr ranks qualities by the profile's item order and ships FLAC above MP3-320.
  Lidarr grabs FLAC only when no lossy release qualifies
  (`k8s/roles/lidarr/tests/test_seed_lidarr_quality_profiles.py::test_a_fallback_quality_ranks_below_every_allowed_quality`).
- **`Standard`'s cutoff is FLAC, the lowest rank, and it upgrades nothing.** Every file meets
  the cutoff, so `wanted/cutoff` lists only albums that also lack tracks. An MP3-320 cutoff put
  every complete FLAC album on that list, and Soularr, which searches it (`search_source =
  all`), re-fetched each one as FLAC in a loop. To upgrade a lossy album, run Lidarr's
  interactive search on it.

## No import list takes All Artist Albums; a library list takes Specific Album

- **A list's Monitor setting decides whether it downloads anything.** The choices are None,
  Specific Album and All Artist Albums. A discovery list (Last.fm, curated, Spotify Followed
  Artists) takes None, with Monitor New Albums set to None or New Albums. A library list
  (Spotify Saved Albums, Spotify Playlists) takes Specific Album, because None adds the
  artists and downloads nothing. No list takes All Artist Albums: it monitors every album of
  every artist the list adds and can fill `/srv/media`, which shares daniel-box's root disk.
  Library lists use the `Standard` quality profile, since a lossless album runs 300-500 MB.
- **Spotify Playlists turns each track into its album.** A 300-track playlist can add up to
  300 wanted albums, compilations included. Liked Songs is not offered as a playlist; copy it
  into an ordinary playlist first.

## The root folder, the download client and the import lists are UI state in `lidarr.db`

- **Lidarr has no Homepage tile**, because Homepage's tiles read each app's key by name.
- **Lidarr's own state lives in `lidarr.db`:** the root folder and the qBittorrent download
  client are configured in the UI and survive through the snapshot, not git. The seed Job
  above declares the quality profiles and the release profile, and re-creates them after a
  revert.
- **Import lists live in `lidarr.db` too.** Settings, Import Lists offers Last.fm tags,
  Lidarr's curated lists, MusicBrainz series and Spotify. A Last.fm tag list needs no Last.fm
  account. Soularr fetches whatever the lists leave wanted.

## The Spotify lists sign in through Lidarr's proxy, and a failing sync never pages

- **The Spotify lists sign in through Lidarr's own proxy, `spotify.lidarr.audio`.** Lidarr
  has no field for a Spotify client ID of its own, so no Spotify developer app or SOPS secret
  is involved. The refresh token sits in each list's settings in `lidarr.db`, and Lidarr
  renews the hour-long access token through the proxy's `/renew` endpoint at every sync. A
  sync whose renewal gets no answer fails with `Http request timed out` from `RefreshToken()`.
  Lidarr retries the renewal at the next sync, so the lists recover by themselves once the
  proxy answers. Re-authentication in a list's settings is needed when the proxy rejects the
  refresh token, or when the sign-in reaches 180 days.
- **A Spotify sign-in ends 180 days after you make it, and a renewal does not extend it**
  ([Spotify's notice](https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration)).
  The sign-in was probably made about 2026-11-26, inferred from the first artists a list added,
  so expect it to end about 2027-05-25. Sign in again on
  Spotify Saved Albums (Settings, Import Lists). Only that list syncs, because Spotify
  Playlists has automatic add off. By Lidarr's source, an ended sign-in logs
  `Error refreshing spotify access token`, not `Http request timed out`.
- **A timeout in `RefreshToken()` is the proxy, not an egress policy.** To tell them apart,
  run `curl -m 30 'https://spotify.lidarr.audio/renew?refresh_token=x'` on daniel-box, outside
  every NetworkPolicy. An answer, even an error status, clears the proxy. A hang that outlasts
  the timeout is the proxy. The proxy's `/renew` hung from daniel-box on 2026-12-09 while its
  `/` answered in under a second, as in
  [Lidarr#6195](https://github.com/Lidarr/Lidarr/issues/6195).
- **A failed sync raises no alert.** Lidarr records an import-list failure only on a manual
  Test, never on a failed sync. So its health check stays clean, System, Status shows nothing,
  and `ArrHealthFailing` in `k8s/roles/observability/files/rules/arr-apps.yaml` has nothing to
  page on. To check a list, press Test on it, or read Lidarr's log for the errors above.

## Stalled downloads belong to autofix-bridge; this role ships none of it

autofix-bridge's Lidarr actuator removes a torrent whose swarm is dead, so Lidarr blocklists
the release and searches again (`k8s/roles/autofix-bridge/files/lidarr_stalls.py`).
`k8s/roles/autofix-bridge/CLAUDE.md` holds its contract, and this role ships none of it.

## Rolling back Lidarr

**After about 2027-01-15 there is no way back to Lidarr 3 with its data.** The operator chose on
2026-12-24 to keep no copy. Lidarr's own zip of 2026-12-18 is the last 3.x database, and
Lidarr deletes it about 2027-01-15. Its name holds `v3.1.6.5079` and `2026.12.18`. B2 prunes the
last Saturday backup that holds it about 2027-01-23. No 3.x snapshot of `lidarr-config` is left.
From then on, a 3.x Lidarr starts empty, so fix a fault in 4.x forward.

The steps below work only while that zip exists.

Lidarr 4 migrates `lidarr.db` one way, so a 3.x image needs an empty `lidarr-config` and then the
zip. Every step is operator-only, and nobody has run them:

1. Download the zip: System, Backup, the file named above. To be able to return to
   4.0, also take a zip with Backup Now and download it, because step 3 destroys the 4.0 database.

2. Suspend `lidarr-snapshot`, then `lidarr`, with the command in step 1 of
   `docs/recovery/drills/volume-snapshot-drills.md`, *Branch 1*.

3. Scale Lidarr to zero, and delete the `lidarr-config` claim once its pod is gone:

    ```bash
    sudo k3s kubectl -n homelab scale deployment/lidarr --replicas=0
    sudo k3s kubectl -n homelab delete pvc lidarr-config
    ```

4. Create the claim again, empty, with `sudo k3s kubectl apply -f <file>`. **Do not leave this to
   Flux.** `lidarr` waits on `lidarr-snapshot`, whose Job fails on a claim that is gone while
   `lidarr`'s inventory still lists it
   (`scripts/renderer/job_files/flux_snapshot.py:resolve`), so Flux would never apply the claim.
   Do not create it between 03:17 and 03:30 UTC: a new `longhorn` volume sits in the daily backup
   group until the hourly reconcile at :17 moves it.

    ```yaml
    apiVersion: v1
    kind: PersistentVolumeClaim
    metadata:
      name: lidarr-config
      namespace: homelab
    spec:
      accessModes: [ReadWriteOnce]
      storageClassName: longhorn
      resources:
        requests:
          storage: 2Gi
    ```

   Go on once `kubectl -n homelab get pvc lidarr-config` reads `Bound`.

5. Land a revert of the pin to `3.1.6.5079-ls53`
   (`sha256:840da67c4cb3994238e3d05002851a0ff8f311eb0a37e622720b1e909ee987c9`), with the
   renovate.json rule reverted too.

6. Once `homelab` holds that revision, resume `lidarr-snapshot`, then `lidarr`. The Job snapshots
   the empty volume, and Flux then applies the 3.x image.

7. Restore the zip through System, Backup, Restore. A 4.0 zip restores only on a 4.0 image.

A bad 4.x deploy is a different case: the pre-apply snapshot covers it, through
`docs/recovery/drills/volume-snapshot-drills.md`.
