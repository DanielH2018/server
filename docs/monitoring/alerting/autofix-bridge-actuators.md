# Automatic Fixes

The `autofix-bridge` sidecar fixes stuck downloads with no one in the loop. It removes, blocklists
and searches again for bad items in the Sonarr, Radarr and Lidarr queues. This page says what each
fix does, what limits it, and which fixes the homelab does without.
`k8s/roles/autofix-bridge/CLAUDE.md` holds the rules for editing the role, and the one env flip that
returns it to report-only.

## The sidecar's blast-radius valves

The sidecar (`files/autofix.py`) polls the Sonarr and Radarr `/api/v3/queue` and blocklists stuck or
poisoned items. It runs live (`DRY_RUN=false`): it blocklists, removes and searches again for real.
Three valves limit it:

- **`GRACE_CYCLES=3`.** An item must stay a candidate for about 15 minutes first.
- **`MAX_ACTIONS_PER_CYCLE=5`.** A larger batch reads as one systemic cause, so the sidecar acts on
  none of them and alerts.
- **`DANGEROUS_MSG_PATTERNS`.** The patterns for poisoned `.exe` releases.

**Sonarr's self-clearing title hold is never a candidate.** Sonarr 4 files an item held for
"Episode has a TBA title and recently aired" as `importBlocked`. Adding it to the blocklist does not help,
because every release of that episode meets the same hold until the title arrives. `is_candidate`
skips an `importBlocked` item whose every message is a hold
(`bridge/common.py:only_title_holds`). monitor-bridge pages the item if the hold outlives
`ARR_TITLE_HOLD_GRACE_H`.

**No valve exempts a bare `error` from a download-client outage.** At Sonarr `4.0.19.2979` and
Radarr `6.3.0.10514`, three facts make one unnecessary. Check them again at each *arr version bump,
before you trust the bare-`error` branch:

- A client outage returns no queue items rather than items at `error`, because
  `DownloadMonitoringService.ProcessClientDownloads` catches `GetItems()` and records a client
  failure.
- Only `RejectedImportService` writes `trackedDownloadStatus=error`.
- Neither app writes a client-outage phrase into `errorMessage`.

## The Lidarr actuator: dead music torrents

Lidarr never fails a stalled download. A torrent whose swarm has no peers stays in its queue
forever, and Lidarr searches for no other release. `files/lidarr_stalls.py` removes such a torrent
through Lidarr's `/api/v1/queue/bulk` with `removeFromClient`, `blocklist` and
`skipRedownload=false`, so Lidarr blocklists the release and searches again.

- **What counts as dead.** qbittorrent reports the torrent `stalledDL` or `metaDL` in its `lidarr`
  category. It has run for 2 hours and received no data for 1 hour
  (`k8s/roles/autofix-bridge/files/lidarr_stalls.py:is_dead`).
- **Why it reads qbittorrent.** Lidarr's `added` is the grab time, and a torrent can wait hours in
  qbittorrent's queue before it starts. Only qbittorrent's `time_active` counts running time, so a
  magnet that has just started is never removed in its first minutes.
- **The DHT valve.** A cycle that reads fewer than 10 DHT nodes names nothing dead, because a
  dropped VPN tunnel stalls every torrent at once. Every Lidarr streak restarts, and the cycle's
  verdict stays up.
- **Its own streaks, and a drain instead of a hold.** The actuator keeps its streaks apart from the
  Sonarr and Radarr ones, so their hold never stops it. A torrent must stay dead for
  `GRACE_CYCLES`. Past `MAX_ACTIONS_PER_CYCLE` such torrents, the cycle removes the longest idle
  and leaves the rest to the next cycle. A dead torrent never clears itself, so a hold would never
  release.
- **A dead release can come back.** Lidarr 3.1.6 grabs a release again after it is on the blocklist, because it
  compares info hashes case-sensitively
  ([Lidarr/Lidarr#6187](https://github.com/Lidarr/Lidarr/issues/6187)). A dead torrent can
  therefore loop every two to three hours. The operator ruled on 2026-12-06 to wait for the
  upstream fix, [Lidarr/Lidarr#6190](https://github.com/Lidarr/Lidarr/pull/6190), rather than skip
  the new search. A skip saves one search per loop and frees no album, because Lidarr still ranks
  the same release first. [The Lidarr pin bump](https://github.com/DanielH2018/server/issues/11532)
  is an open issue.
- **Its own failure.** An unreachable Lidarr or qbittorrent fails the cycle's verdict, and the
  message still carries the Sonarr and Radarr verdict beside the error. An unreachable Sonarr or
  Radarr does not stop this actuator.
- **Turning it off.** An empty `LIDARR_API_KEY` or `QBT_API_KEY` turns the actuator off and leaves
  Sonarr and Radarr running. `DRY_RUN` covers it too.

## The Lidarr failed-import actuator: import what fits, blocklist the rest

Lidarr's automatic import refuses a whole album for small mismatches, such as one bonus file that
matches no track, or one missing track. The download then sits in the queue as `importFailed`.
`files/lidarr_imports.py` does the Manual Import step for you.

- **Which items it touches.** An `importFailed` record whose every message is one of the match
  failures in `MATCH_FAILURES`: unmatched or missing tracks, an album match under 80%, not an
  upgrade, or fewer tracks than the existing release. Any other message, such as a path or
  permission error, leaves the item alone, so a systemic failure never reaches the blocklist. The
  item must stay failed for `GRACE_CYCLES`.
- **How it finds the release.** It reads the download through Lidarr's manual-import view, which
  names the recording each file matched. It compares the files with each release of the album whose
  track count is close (`k8s/roles/autofix-bridge/files/lidarr_imports.py:fit`). A file pairs with
  a track of the same recording, and otherwise with a track of the same title, because MusicBrainz
  can give one song a different recording on each release. A release fits when every track is
  covered, or all but one on a release of 8 or more tracks, with at most 2 files left over.
- **A download of several albums** has one queue record per album and counts as one item, only when
  every record failed on match failures. The actuator compares each incomplete album with its own
  files alone (`k8s/roles/autofix-bridge/files/lidarr_imports.py:album_files`). One command imports
  every album that fits, because Lidarr marks the download imported after the first command. The
  report line names an album that fits no release, and that album stays wanted.
- **What it does.**
  - **A fit** is imported with Lidarr's `ManualImport` command, pinned to that release.
  - **No fit, or an album that is already complete,** means removal with blocklist and a new
    search. A failed upgrade is never imported over the files the album has. On a partial album,
    only the tracks the library lacks are imported.
  - **A download that Lidarr's history shows imported** but whose record lingers is dismissed,
    with no blocklist and no search.
- **One item that fails.** An HTTP error or a timeout leaves that item for a later cycle, and the
  actuator still handles the items after it. The cycle's verdict goes down and names the item. The
  item counts toward `MAX_ACTIONS_PER_CYCLE`, because one file read can wait 60 seconds and a cycle
  that runs too long trips the liveness probe. Later cycles take it after every item that failed
  longer ago or not at all.
- **Its report.** One line in the container log per action, naming the release and the counts.
- **Turning it off.** An empty `LIDARR_API_KEY` turns it off, and `DRY_RUN` covers it.

## Nothing searches the torrent indexers again for a missing album

Lidarr searches an album's indexers once, when the album is added, and after that reads only RSS
sync. Soularr keeps searching Soulseek for every wanted album (`k8s/roles/slskd/CLAUDE.md`). An
album that neither finds stays missing until you get it by hand. The operator accepted that on
2026-12-23.

## The two host-plane jobs that have no successor

- **Disk autoprune.** Nothing prunes disk on the cluster nodes, so `HostDiskFull` alerts without
  any remediation, on purpose.
- **The fake-remux scan and replacement.** Configarr rejects the release groups that shipped fake
  Remux files (`Fake/Mislabeled Remux Groups`). A mislabelled file from any other group raises no
  warning.

## The survey that decided what this role does NOT fix

The *arr queue was the best case for an automatic fix, and disk was the one other case where a fix
adds something. Do not propose these again: Prowlarr indexers, B2, recyclarr (since replaced by
configarr) and targets. They recover through backoff, liveness probes and Renovate already cover the
restarts and images, or they need a person.

## Why it works this way

- **2026-09-18.** A fourth valve, `CLIENT_ERROR_PATTERNS`, was removed because none of its premises
  held at the pinned versions.
- **2026-11-29.** The sidecar had put about 20 releases of one episode on the blocklist over the TBA title
  hold, so that hold is never a candidate.
- **2026-12-23.** The operator retired the fake-remux jobs. They had replaced nothing since
  2026-08-08. Disk autoprune was retired on 2026-08-14.
