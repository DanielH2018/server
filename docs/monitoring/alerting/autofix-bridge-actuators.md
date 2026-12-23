# autofix-bridge actuators — how each plane works, and what it refuses to do

`k8s/roles/autofix-bridge/CLAUDE.md` is the role doc, and it keeps the contract: the
two planes stay separate, each is reversible by one env flip, and nothing deletes before a
replacement is verified genuine. This page is the working-out — each actuator's mechanics, the
valve that was retired and why, and the commands for running either cron by hand. A session
reads it when it edits an actuator (#2989).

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

## The host plane, and the prune that has no successor

The two fake-remux timers run on daniel-box from `hosts/components/fake-remux`, whose `CLAUDE.md` owns their schedule, lock and contract. The disk-autoprune cron retired on 2026-08-14 with no successor: nothing prunes disk on the cluster nodes, so monitor-bridge's Root Disk pager is alerting without remediation, deliberately.

## fake-remux scan: what counts as fake

`fake_remux.py scan`, whose shell is `hosts/components/fake-remux/files/fake_remux_lib/fake_remux_scan.py`
and whose pure core is `fake_remux_logic.py` beside it, deployed to
`/usr/lib/homelab/fake-remux/`, daily at `04:45`, configured from
`/etc/autofix-fake-remux/config.env` (0600). It is ffprobe-backed detection of files whose
quality claims a **Remux** but whose video stream is a re-encode, by either of two tells:

- **Long GOP.** A real remux keyframes about every 1-2s, so anything past `GOP_MAX_S`=5 is a
  re-encode.
- **A consumer re-encoder ENCODER tag** — `x264`, `x265`, `*_qsv`, `*_nvenc`, `Lavc`,
  handbrake and the like. This is the cheap metadata-only tell.

This **supersedes** the codec heuristic that lived in the sidecar until 2026-07-17: it is
definitive and independent of codec, resolution and size, so it catches an AVC remux that is
really an AVC re-encode and needs no 2160p exclusion.

It runs the host's `ffprobe` directly, because daniel-box runs no Docker. `HOST_DATA_ROOT` maps
Sonarr's `/data` view to the host path. A probe
glitch, a missing binary or a wrong path SKIPS the file rather than flagging it, which is
fail-safe: the scan seeds a ledger the live reconciler acts on, so a false positive costs a
real file. The scan never deletes or re-searches itself — each newly found fake is seeded
into the ledger (`/var/lib/autofix-fake-remux/replacements.json`) for the reconciler.
`MAX_PER_SCAN`=5 is the blast valve, so a whole-library match acts on none and alerts. The
pure core is unit-tested in `test_fake_remux_logic.py`.

## fake-remux reconcile: search first, delete last

`fake_remux.py replace`, whose shell is `files/fake_remux_lib/fake_remux_replace.py` and whose pure
core is `fake_remux_replace_logic.py` beside it, every 20 minutes,
same config.env. It reads the ledger the scan seeded, interactive-searches Sonarr for a clean
replacement, grabs it, waits for the download, ffprobes it the same way the scan does, and
only deletes the fake and lets Sonarr import **once the replacement is verified genuine**.

Each ledger record is in one `State`, and
`hosts/components/fake-remux/files/fake_remux_lib/fake_remux_ledger.py:TRANSITIONS` lists the
moves between them. `move` refuses any other, and a reconcile over a ledger that holds an unknown
state fails before it calls Sonarr, so the state file pages.

`autofix_fake_remux_policy` renders `/etc/autofix-fake-remux/policy.json`, which picks the
candidate: denied and preferred release groups, preferred indexers, a depreferenced but not
banned codec list, and a size band.

The delete goes through Sonarr's episode-file DELETE API, so whether the fake lands in the OS
trash or is removed outright is Sonarr's own Media Management → Recycling Bin setting, not
something this policy controls.

`FAKE_REMUX_REPLACE_MODE` is the gate: `off` detects only, `shadow` logs intended grabs to
`outcomes.jsonl` with zero Sonarr mutations, and `live` grabs, deletes and imports.
**daniel-box runs `live`** (`autofix_fake_remux_replace_mode` in `hosts/daniel-box/vars.yml`),
so it deletes and re-grabs for real. The template default is `shadow`, but the inventory
override to `live` is the intended setting, confirmed by the operator — do not "restore" it to
shadow. Ledger and outcome state live under `/var/lib/autofix-fake-remux/`.

## Host-cron wiring

The state dir `/var/lib/autofix-fake-remux` is created `sys_user`-owned. Both crons import the
shared `hosts/lib/host_lib.py` and run via `uv run --no-project --python <pin>`, the `host_python_version` pin in
`estate/vars.yml`. monitor-bridge no longer reads these state files, so no
deploy order applies between `autofix-bridge` and `monitor-bridge`: `fake-remux-health` reads
the state files itself and writes three textfile verdicts. The `other-setup-checks` rules read
only `mkv-attachment-repair`.

## Running either cron by hand

The two fake-remux crons live in `hosts/components/fake-remux/files/`; the paths below are
relative to that role.

Scan, live but report-only:

```bash
SONARR_API_KEY=… ARR_DISCORD_WEBHOOK_URL= STATE_FILE=/tmp/x.json \
  PYTHONPATH=hosts/lib \
  /usr/bin/uv run --no-project --python 3.15.3 files/fake_remux.py scan
```

Reconcile, in shadow so it has no side effects:

```bash
FAKE_REMUX_REPLACE_MODE=shadow SONARR_API_KEY=… LEDGER_FILE=/tmp/l.json \
  REPLACE_STATE_FILE=/tmp/rs.json OUTCOMES_FILE=/tmp/o.jsonl \
  PYTHONPATH=hosts/lib \
  /usr/bin/uv run --no-project --python 3.15.3 files/fake_remux.py replace
```

Unit tests: `uv run pytest k8s/roles/autofix-bridge/tests` for the sidecar, and `uv run
pytest hosts/components/fake-remux/tests` for the fake-remux logic suites.

## The survey that decided what this role does NOT fix

The *arr queue was the best-fit case in the fleet, and disk was the one other genuinely
additive one. prowlarr indexers, b2, recyclarr and targets were each evaluated and REJECTED —
they self-heal through backoff, or autoheal and watchtower already cover the restarts and
images, or they need a human. recyclarr itself was retired 2026-07-17 and replaced by
configarr. Do not re-propose these.

## Tunables

`autofix_fake_remux_gop_max_s` and `autofix_fake_remux_max_per_scan` bound detection. No
inventory file sets them, so the `default(5)` in
`hosts/components/fake-remux/templates/fake-remux.config.env.j2` applies to both.
`autofix_fake_remux_replace_mode` (off/shadow/live) gates the reconciler, and
`hosts/daniel-box/vars.yml` sets it. `autofix_fake_remux_policy`, also in that
host_vars file, is the git-tracked selection-policy dict rendered to `policy.json`.
