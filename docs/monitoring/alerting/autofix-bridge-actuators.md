# autofix-bridge actuators — how each one works, and what it refuses to do

`k8s/roles/autofix-bridge/CLAUDE.md` is the role doc, and it keeps the contract: what the
sidecar may change, and the one env flip that returns it to report-only. This page is the
working-out — each actuator's mechanics, the valve that was retired and why, and the jobs that
retired with no successor. A session reads it when it edits an actuator (#2989).

## The sidecar's blast-radius valves

The sidecar (`files/autofix.py`) polls sonarr and radarr `/api/v3/queue` and auto-blocklists
stuck or poisoned items. It has been LIVE (`DRY_RUN=false`) since 2026-07-06: it blocklists,
removes and re-searches for real. Three valves bound it — `GRACE_CYCLES=3`, so an item must
stay a candidate for about 15 minutes first; `MAX_ACTIONS_PER_CYCLE=5`, so a mass flag reads
as a systemic cause and acts on NONE while alerting; and `DANGEROUS_MSG_PATTERNS`, the
poisoned-`.exe` class.

**Sonarr's self-clearing title hold is never a candidate.** Sonarr 4 files an item held for
"Episode has a TBA title and recently aired" as `importBlocked`. Adding it to the blocklist does
not help, because every release of that episode meets the same hold until the title
arrives. On 2026-11-27 and 2026-11-29 the sidecar put about 20 releases of one episode on
the blocklist this way (#10835). `is_candidate` skips an `importBlocked` item whose every message is a hold
(`bridge/common.py:only_title_holds`). monitor-bridge pages the item if the hold outlives
`ARR_TITLE_HOLD_GRACE_H`.

**A fourth valve was retired because it was inert.** `CLIENT_ERROR_PATTERNS` exempted a bare
`error` whose `errorMessage` named a download-client outage. The sidecar dropped it on 2026-09-18
after all three of its premises were checked at the pinned Sonarr `4.0.19.2979` and Radarr
`6.3.0.10514`:

- A client outage returns no queue items rather than items at `error` —
  `DownloadMonitoringService.ProcessClientDownloads` catches `GetItems()` and records a client
  failure.
- `trackedDownloadStatus=error` is written only by `RejectedImportService`.
- None of the valve's five phrases is a string either app writes into `errorMessage`.

**A future *arr bump re-opens the question.** Re-check the three premises above against the new
tag before trusting the bare-`error` branch.

## The Lidarr actuator: dead music torrents

Lidarr never fails a stalled download. A torrent whose swarm has no peers stays in its queue
forever, and Lidarr searches for no other release. The sidecar's third actuator,
`files/lidarr_stalls.py`, removes such a torrent each cycle through Lidarr's
`/api/v1/queue/bulk` with `removeFromClient`, `blocklist` and `skipRedownload=false`, so Lidarr
blocklists the release and searches again.

- **What counts as dead.** qbittorrent reports the torrent `stalledDL` or `metaDL` in its
  `lidarr` category. It has run for 2 hours and received no data for 1 hour
  (`k8s/roles/autofix-bridge/files/lidarr_stalls.py:is_dead`).
- **Why it reads qbittorrent.** Lidarr's `added` is the grab time, and a torrent can wait hours
  in qbittorrent's queue before it starts. Only qbittorrent's `time_active` counts running time,
  so a magnet that has just started is never removed in its first minutes.
- **The DHT valve.** A cycle that reads fewer than 10 DHT nodes names nothing dead, because a
  dropped VPN tunnel stalls every torrent at once. Every Lidarr streak restarts, and the
  cycle's verdict stays up.
- **Its own streaks, and a drain instead of a hold.** The actuator keeps its streaks apart
  from Sonarr's and Radarr's, so their hold never stops it. A torrent must stay dead for
  `GRACE_CYCLES`. Past `MAX_ACTIONS_PER_CYCLE` grace-met torrents, the cycle removes the
  longest idle and leaves the rest to the next cycle. A dead torrent never clears itself, so a
  hold would never release.
- **A dead release can come back.** Lidarr 3.1.6 grabs a release again after this actuator
  adds it to the blocklist, because it compares info hashes case-sensitively
  ([Lidarr/Lidarr#6187](https://github.com/Lidarr/Lidarr/issues/6187)). The blocklist entry
  holds qbittorrent's uppercase hash, and the indexer reports it in lowercase. A dead torrent can
  therefore loop every two to three hours: grab, removal, re-search, and the same grab again.
  The operator ruled on 2026-12-06 to wait for the upstream fix,
  [Lidarr/Lidarr#6190](https://github.com/Lidarr/Lidarr/pull/6190), rather than skip the
  re-search here. A skip saves one search per loop and frees no album, because Lidarr
  still ranks the same release first.
  [#11532](https://github.com/DanielH2018/server/issues/11532) tracks the Lidarr pin bump.
- **Its own failure.** An unreachable Lidarr or qbittorrent fails the cycle's verdict, and
  the message still carries the Sonarr and Radarr verdict beside the error. An unreachable
  Sonarr or Radarr does not stop the Lidarr actuator.
- **Turning it off.** An empty `LIDARR_API_KEY` or `QBT_API_KEY` turns the actuator off and
  leaves Sonarr and Radarr running. `DRY_RUN` covers it as it covers the other two.

## The Lidarr backlog search: missing albums, a batch at a time

Lidarr searches an album's indexers once, when the album is added. Its scheduled tasks hold
RSS sync and no backlog search, so an album nothing matched on its first search is never
searched on the torrent indexers again. Soularr covers Soulseek on its own loop. The
sidecar's fourth actuator, `files/lidarr_backlog.py`, covers the torrent indexers. The
operator ruled it on #11395.

- **What it sends.** One `AlbumSearch` command through `/api/v1/command`, naming up to
  `BACKLOG_BATCH` (10) monitored missing albums. Never-searched albums go first, then the
  least recently searched (`k8s/roles/autofix-bridge/files/lidarr_backlog.py:choose`). An
  album with a Lidarr queue record is skipped, because a search for it would only re-grab
  what is queued. The actuator never sends `MissingAlbumSearch`, which searches every
  missing album at once.
- **How it is paced.** Lidarr's own `lastSearchTime` is the clock. No batch goes out while
  any missing album was searched within `BACKLOG_INTERVAL` (6 hours), so a pod restart does
  not search again early. The process also holds its own copy of the interval after each
  batch, so a Lidarr that records no search time cannot turn it into a search every cycle.
  About 90 missing albums take about two days to rotate.
- **Its report.** Each batch posts one Discord line naming its albums. A held cycle posts
  nothing and adds `backlog held: <album> searched <N>h ago` to the cycle's verdict.
- **What it cannot fix.** A search only grabs what the `Standard` profile approves. On
  2026-12-04 Lidarr approved no release for ten of the twelve albums Soulseek excludes, and
  for *1* it approved only other Beatles albums whose titles carry a year.
- **Turning it off.** `BACKLOG_BATCH=0` or an empty `LIDARR_API_KEY` turns it off alone.
  `DRY_RUN` covers it as it covers the others.

## The Lidarr failed-import actuator: import what fits, blocklist the rest

Lidarr's automatic import refuses a whole album for small mismatches. One bundled bonus file
that matches no track does it, as does a download whose files Lidarr spreads across two
releases of the album, or one missing track. The download then sits in the queue as
`importFailed` until someone runs Manual Import by hand. The sidecar's fifth actuator,
`files/lidarr_imports.py`, does that step instead.

- **Which items it touches.** An `importFailed` record whose every message is one of the
  match failures in `MATCH_FAILURES`: unmatched or missing tracks, an album match under 80%,
  not an upgrade, or fewer tracks than the existing release. Any other message, such as a
  path or permission error, leaves the item alone, so a systemic failure never reaches
  the blocklist. The item must stay failed for `GRACE_CYCLES`.
- **How it finds the release.** It reads the download through Lidarr's manual-import view,
  which names the recording each file matched. Then it compares the files with each release
  of the album whose track count is close (`k8s/roles/autofix-bridge/files/lidarr_imports.py:fit`).
  A file pairs with a track of the same recording, and otherwise with a track of the same
  title, because MusicBrainz can give one song a different recording on each release. A
  release fits when every track is covered, or all but one on a release of 8 or more tracks,
  with at most 2 files left over.
- **A download of several albums** has one queue record per album and is one item, which
  counts only when every record failed on match failures. Each album that is not complete is
  compared with its own files alone
  (`k8s/roles/autofix-bridge/files/lidarr_imports.py:album_files`): the files Lidarr matched to
  a sibling album and the files it matched to nothing are left out, because they would count as
  left over against every album. One command imports every album that fits, because Lidarr marks
  the download imported after the first command. An album that fits no release is named on the
  Discord line and stays wanted.
- **What it does.**
  - **A fit** is imported with Lidarr's `ManualImport` command, pinned to that release.
    Lidarr marks the download imported once every file the command names imports.
  - **No fit, or an album that is already complete,** means removal with blocklist and
    re-search, as the dead-torrent actuator does. A failed upgrade is never imported over
    the files the album has. On a partial album, such as one the track-fetch sidecar in
    `k8s/roles/slskd/` filled in part, only the tracks the library lacks are imported.
  - **A download Lidarr's history shows imported** but whose record lingers is dismissed,
    with no blocklist and no search.
- **One item that fails.** An HTTP error or a timeout leaves that item for a later cycle, and
  the items after it are still handled. The cycle's verdict goes down and names the item. The
  item counts toward `MAX_ACTIONS_PER_CYCLE`, because one file read can wait 60 seconds and a
  cycle that runs too long trips the liveness probe. Later cycles take it after every item
  that failed longer ago or not at all, so it never holds up the rest.
- **Its report.** One Discord line per action, naming the release and the counts behind it.
- **Turning it off.** An empty `LIDARR_API_KEY` turns it off, and `DRY_RUN` covers it.

## The two host-plane jobs that have no successor

- **Disk autoprune** retired on 2026-08-14. Nothing prunes disk on the cluster nodes, so
  monitor-bridge's Root Disk pager is alerting without remediation, deliberately.
- **The fake-remux scan and replacement jobs** retired on 2026-12-23, by operator ruling on
  #13141. They looked for files labelled Remux whose video was a re-encode and replaced them
  through Sonarr. They had replaced nothing since 2026-08-08, and three weeks of nightly scans
  flagged no file. Configarr still rejects the release groups behind the original problem
  (`Fake/Mislabeled Remux Groups`). A mislabelled file from any other group raises no warning.

## The survey that decided what this role does NOT fix

The *arr queue was the best-fit case in the fleet, and disk was the one other genuinely
additive one. prowlarr indexers, b2, recyclarr and targets were each evaluated and REJECTED —
they self-heal through backoff, or autoheal and watchtower already cover the restarts and
images, or they need a human. recyclarr itself was retired 2026-07-17 and replaced by
configarr. Do not re-propose these.
