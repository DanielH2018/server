# Jellyfin plugins — the per-plugin record and the settled decisions

Working-out moved off `k8s/roles/jellyfin/CLAUDE.md` (#2991), which a session reads on every
touch of the media server. The role doc keeps the rules; this page keeps what each installed plugin
is, what a move to the next Jellyfin line needs, the live census of what the pod loads,
the three plugin decisions that outlived their issues, and the transcoding settings that live
only on the config volume.

## Moving to a new Jellyfin line

Ask this before planning an image bump: does every installed plugin publish a build for the new
line? The image moves only when all four do, in one PR with all four pins, because Jellyfin's
loader rejects an ABI-mismatched plugin **without logging a failure**. The pod stays healthy and
the rollout stays green (the #1648 silence).

The move from 10.11.11 to 12.4 (2026-11-23) is the worked example. ani-sync 4.7.0.0 declares
`targetAbi 12.4.0.0`, which set the image. Intro Skipper `12.0/v12.0.8.0` also declares 12.4.0.0.
Webhook 22.0.0.0 and Merge Versions `12.0.1` declare 12.0.

Three facts from Jellyfin's 12.0 release notes govern any move across that line:

- **The database migration is one-way.** A 12 server rewrites the library database on first
  boot, and a 10.11 image cannot open the result. Right after such a move, the rollback is the
  `jellyfin-config` snapshot the `jellyfin-snapshot` Job took before it, restored with
  `scripts/backup/volume_revert.py` (`docs/recovery/drills/volume-snapshot-drills.md`, *The entry point*), and a
  revert of the image and plugin pins. Watch history recorded after the upgrade is lost. The Job
  keeps that snapshot until the next change of the Jellyfin image, a rebuild of the same version
  included (`k8s/roles/volume-snapshot/CLAUDE.md`). The 10.11 snapshot was pruned before
  the Job had that rule, and no B2 backup predates the upgrade, so no way back to 10.11 keeps
  the library database.
- **A full library scan is required after the upgrade.** 12.0 removes alternate versions that
  were auto-resolved rather than merged by hand, and the scan restores them. The first scan
  takes much longer than usual.
- **Legacy authorization is off.** The `X-Emby-Token`, `X-MediaBrowser-Token` and
  `X-Emby-Authorization` headers, the `api_key` query parameter and the `/emby/*` routes stop
  working. A client sends `Authorization: MediaBrowser Token="<key>"` or `?ApiKey=`.
  `scripts/diagnostics/postflight.py:check_jellyfin_key` already does.

SSO-Auth publishes no 12 build; the section below has why it is gone.

## The four installed plugins

- **`jellyfin-ani-sync`** syncs watch status to AniList but never a score, so it is safe alongside a
  rating set by hand on AniList. Its zip is installed by a `python:3.15-alpine` init container —
  `defaults/main.yml` explains the `unzip`/uid-ownership prerequisites.
- **Intro Skipper** is a second init container of the same shape, into the same
  `/config/data/plugins`. Two things differ: its release line is per *Jellyfin* release
  family — the repository tags `10.11/v…` and `12.0/v…` in parallel, and every Jellyfin 12 build
  ships on `12.0/` while its `targetAbi` climbs (12.0.8.0 declares 12.4) — and its zip carries
  only `IntroSkipper.dll`, so the init container writes `meta.json`
  itself rather than letting Jellyfin invent one from the directory name. It draws no UI of its own:
  it publishes timestamps through Jellyfin's Media Segments API and the clients render the skip
  button, so nothing here writes `/usr/share/jellyfin/web`.
- **Webhook** is Jellyfin's own first-party plugin, sending playback and library events to an HTTP
  endpoint. Nothing consumes them yet, so the repo owns the install and the destination is dashboard
  state. Each major targets one Jellyfin line — 21.0.0.0 declares `targetAbi 10.11.8.0` and
  22.0.0.0 declares `12.0.0.0` — so a newer major is the wrong one until the image reaches its
  ABI. Its zip carries its own
  `meta.json`, so unlike Intro Skipper nothing writes one. Its Renovate manager (added for #1557) is
  the odd one out: Webhook ships from `repo.jellyfin.org` rather than a GitHub release, so the
  manager tracks the `jellyfin/jellyfin-plugin-webhook` tags (a bare major, `v21`) and carries the
  Jellyfin-line ceiling in `extractVersionTemplate` — raise that anchor only when the image
  reaches the next major's `targetAbi`.
- **Merge Versions** collapses the several files one movie can have — 1080p beside 2160p, a remux
  beside a web-dl — into a single library entry whose versions the client offers in a picker. It is
  third-party (`danieladov/jellyfin-plugin-mergeversions`) and absent from the official
  `repo.jellyfin.org` manifest, so its `targetAbi`, `guid` and digest come from the plugin's own
  published manifest (`danieladov/JellyfinPluginManifest`) and release asset. Upstream tags the
  release LINE by Jellyfin version — `10.11.0.1` and `12.0.1` are the two live lines, and the 12
  line's tags have three parts — so the pin follows the line the image runs. Its zip carries the DLL alone, so this install is Intro
  Skipper's shape, not Webhook's. Which libraries it merges is dashboard state on the PVC.

## Why the four installers are duplicated rather than looped

Each installer is pinned by literal string assertions in its own test file, and a textual guard stops
seeing what it guards once the thing it reads moves behind an indirection. The duplication is what
keeps four independent guards honest, so fold them into a loop only by replacing those assertions
with something that still fails on a wrong pin.

## Every plugin the pod actually loads

The installers are not the whole set — the image bundles several of its own — so read the live census
from the pod's own log, which needs no API key:

```
kubectl -n homelab logs <pod> -c jellyfin | grep 'Loaded plugin:'
```

The plugins this role installs, each guarded by its own test file, read from `defaults/main.yml`
(the 2026-09-28 census, #2873, found five, and Media Cleaner has since been removed):

--8<-- "assets/generated/fragments/jellyfin-plugin-pins.md"

Read 2026-09-28 (#2873), grouped by who owns the version:

- **Installed by this role**: the table above. Merge Versions arrived in #1616. Three plugins were
  installed and later removed — Trakt (#1617), SSO-Auth (#1648, removed #1674) and Media Cleaner
  (#1619, removed #12484); `sweep-unlisted-plugins` keeps all three off.
- **Bundled with the image**, so they move with `jellyfin_k8s_image` and need no pin here: `AudioDB`,
  `MusicBrainz`, `OMDb`, `Studio Images`, `TMDb` — each at the server version.
- **Unmanaged state on the `jellyfin-config` PVC** — **this group is empty**, and that is #1648's
  outcome rather than an omission. `SSO-Auth 4.0.0.4` was its last member: installed through the
  dashboard, with no pinned version, no checksum and no recorded `targetAbi`, so an image bump could
  silently drop it. #1648 brought it under an init container and #1674 then removed the plugin
  outright. Every plugin the pod loads is therefore named in git, at the version git names.

Plugin CONFIGURATION is not in git and cannot be: Webhook's destination and the libraries Merge
Versions merges live under `/config/data/plugins/configurations/` on this PVC. Same shape as bazarr's
provider list.

## Plugin analyses that outlive their decision

Recorded so the next reader does not re-derive them or re-open a settled call.

### Trakt: installed under #1617, removed 2026-09-10

Trakt was the sixth plugin this role installed and was removed at the operator's request the same
day, before the `trakt.tv` OAuth device authorisation (#1664) was ever completed. Two things about the
removal are not obvious from the diff:

- **Dropping the install container is not a removal.** The install wrote
  `/config/data/plugins/Trakt_30.0.0.0` onto the `jellyfin-config` PVC, Jellyfin scans that directory
  on every start, and the read-only ServiceAccount cannot exec into the pod. An init container is the
  repo's only write path to the PVC, so the uninstall is one too. A `remove-trakt` container swept
  `Trakt_*` and `configurations/Trakt.xml` on every start until #2873 folded it into
  `sweep-unlisted-plugins`. A dashboard reinstall therefore does not survive a restart, which is the
  intended state — the repo owns which plugins load.
- **The write-back analysis that gated the install** — a live rating-write HTTP route with no
  automatic caller, and an import task that can clear watch state but ships with no trigger and
  `SkipUnwatchedImportFromTrakt = true` — is in git history at the commit that added that section
  (`git log -S 'SyncFromTraktTask' -- k8s/roles/jellyfin/CLAUDE.md`). Re-read it before
  reinstalling; it was read from the `v30` tag and a Jellyfin 12 port on `v31`+ could restructure any
  of it.

### SSO-Auth: installed #1648, removed #1674 on 2026-09-10

It was the only auth layer in front of the public route beyond Jellyfin's own local accounts. #1674
identified it as a blocker on the Jellyfin 12 image line: upstream `9p4/jellyfin-plugin-sso`
publishes no 12 build, and its newest release (`4.0.0.4`) still declares `targetAbi 10.11.0.0`. The
operator's call was to remove it and accept local accounts on the route, with the route gated —
which protects the route but breaks native clients that cannot complete Authelia's browser login —
declined explicitly. Re-raising that is a decision, not a fix.

Authelia's `jellyfin` OIDC client went in the same change. `authelia_client_password_hash` is left in
SOPS, unreferenced by the k8s role, because the archived Docker authelia role still names it.

### Media Cleaner: installed #1619, removed #12484 on 2026-12-17

Media Cleaner deleted watched or aged media by rule, the same job Maintainerr does. The operator
ruled on 2026-12-17 to remove it, so Maintainerr is the only thing that deletes library media
(`k8s/roles/maintainerr/CLAUDE.md`). Media Cleaner had deleted nothing since 2026-11-19: every
run logged that cleanup was paused because legacy settings were migrated to rules.

**HISTORY —** `sweep-unlisted-plugins` removed its `Media Cleaner_<version>` directory on the
first start after the removal.

Its rules stay in `configurations/` on the PVC, because the sweep never
touches that directory, and no loaded plugin reads them. A reinstall through the dashboard does
not survive a restart.

## Why the snapshot cap is 16 GiB and deliberately loose

The rules are in the role doc, *The snapshot-space cap on `jellyfin-config`*: Longhorn accepts
no cap smaller than `Volume.Spec.Size` × 2, and a reached cap refuses rather than prunes. This
page keeps the headroom measurement. About 1.9 GiB of live snapshots on 2026-09-10 sat against
the 16 GiB cap.

The latch in #1560 is still reachable over a long time. One of the three copies is from before
the last change of the Jellyfin image, it has no age limit, and it grows while Jellyfin stays on
one image. The operator accepted that on 2026-12-24. When the cap fills, `jellyfin-snapshot`
fails and names the numbers. To clear it, delete one of the volume's snapshots, then the failed
Job, and Flux creates the Job again. Both deletes are operator-only. `actualSize` was not used
to size the cap, because it counts allocated blocks including the snapshot chain, so it
overshoots what the filesystem holds.

## Transcoding settings

The transcoding settings in /config/encoding.xml are dashboard state on
`jellyfin-config`, which B2 backs up weekly. A restore brings them back as of the last run. This section is the written copy.

Jellyfin rewrites encoding.xml on every admin save, so the repo does not
template it: a template would revert every dashboard change.

Transcoding, as Jellyfin's own `ffmpeg` command lines in the homelab Loki store
showed on 2026-12-10, over 324 transcodes in 30 days:

- **Hardware acceleration: VAAPI** on `/dev/dri/renderD128`, the AMD GPU.
  Every video transcode encodes with `h264_vaapi` at `-rc_mode VBR`. Most also
  decode in hardware (`-hwaccel vaapi`); the rest decode in software.
- **Filter device: Vulkan.** Subtitle burn-in and tone mapping run through
  `libplacebo` on Vulkan, then map back to VAAPI for the encode.
- **Tone mapping: on**, through `libplacebo` with `tonemapping=bt.2390` and
  `peak_detect=0`. An HDR10 source (`bt2020`, `smpte2084`) is mapped to
  BT.709.
- **VPP tone mapping: off.** It is Intel's QSV filter, and Mesa's `radeonsi`
  driver has no HDR processing for `tonemap_vaapi`.

To read these again, query
`{namespace="homelab",container="jellyfin"} |~ "TranscodeManager: /usr"`.

Three transcoding values never reach a command line, and no session can read
encoding.xml itself: transcode throttling, segment deletion, and the
hardware-decode codec list. The operator holds them under Dashboard >
Playback > Transcoding.

[#11689] tracks the record of the three values above.

[#11689]: https://github.com/DanielH2018/server/issues/11689

## What the verify Jobs check

`k8s/roles/jellyfin/builder.py:verify_job` runs `files/jellyfin_verify.py`, which makes two checks: the render node opens, and the library sits at the depth Jellyfin's database expects, with a real file readable.

The Job's pod is built like jellyfin's, with the same device request, render group, PUID and both read-only `media-data` mounts. It checks that wiring and not the live pod. It dials no Service and no API, so it needs no fence peer and no Role.

The VAAPI encode and the HDR tone-mapping check have no Job form. The Job image has no `ffmpeg`, and the Job census forbids spawning a process and opening a socket. The operator ruled on #5451 that the flip drops both.

`k8s/roles/jellyfin/builder.py:snapshot_cap_job` is the snapshot cap, as a mutation Job. Both Jobs' specs embed a digest of jellyfin's rendered Deployment, so every change that rolls jellyfin renames them and Flux runs them again. `scripts/renderer/tests/manifests/test_renderer_job_census.py::test_the_live_bundle_passes_every_row` runs the Job census over both Jobs.

## Why the cast photos left the backup

The cast photos under `/config/data/metadata/People` held 245 MB of the `jellyfin-config` claim's 410 MB, and they grow with every new show. Jellyfin downloads them again on the next metadata refresh, so the operator ruled on 2026-12-03 that they leave backup.

## How the installers sweep and hold plugin versions

`sweep-unlisted-plugins` removes every plugin this role does not install (#2873). Dropping an installer is not a removal, because the install wrote `<Name>_<Version>` onto the PVC and Jellyfin scans that directory every start. The sweep runs before the installers and skips `configurations/` by name. It matches names, not versions by design, so a newer directory that `Update Plugins` downloaded survives it. The per-start hold below removes that one.

Each installer holds its own version on every start (#2905), through two steps that both sit outside the `already installed` branch, which is the branch a restart takes. The superseded sweep removes every `<Name>_*` directory the pin does not name. `autoUpdate: false` goes into the plugin's `meta.json`, which stops the fetch recurring, because it defaults to true. The sweep runs after the download, so a failed install leaves the working version in place.

Webhook ships a zip with its own `meta.json`, which the installer unpacks as is. Intro Skipper and Merge Versions ship a DLL-only zip, so the init container writes `meta.json`, or Jellyfin invents one from the directory name.

Intro Skipper tags `10.11/v...` and `12.0/v...` in parallel. Each Webhook major targets one Jellyfin line. Merge Versions tags the release line by Jellyfin version.
