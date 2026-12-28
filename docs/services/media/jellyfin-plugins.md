# Jellyfin Plugins

Jellyfin runs two plugins that this repo installs and pins: Ani-Sync and Intro Skipper. The image
brings a few of its own, and a sweep removes every other plugin at each start. This page covers
the plugins, the move to a new Jellyfin line, the snapshot cap and the transcoding settings.
`k8s/roles/jellyfin/CLAUDE.md` holds the rules for editing the role.

## Moving to a new Jellyfin line

Before you plan an image bump, check that every installed plugin publishes a build for the new
line. Change the image and both plugin pins in one PR. Jellyfin rejects a plugin built for the
wrong ABI **without logging a failure**, and the pod stays healthy.

The move from 10.11.11 to 12.4 on 2026-11-23 is the worked example. Ani-Sync 4.7.0.0 declares
`targetAbi 12.4.0.0`, which set the image. Intro Skipper `12.0/v12.0.8.0` declares the same.

Three facts from Jellyfin's 12.0 release notes apply to any move across that line:

- **The database migration is one-way.** A 12 server rewrites the library database on first
  boot, and a 10.11 image cannot open the result. To roll back right after such a move, restore
  the `jellyfin-config` snapshot the `jellyfin-snapshot` Job took before it, with
  `scripts/backup/volume_revert.py`
  (`docs/recovery/drills/volume-snapshot-drills.md`, *The entry point*), and revert the image and
  plugin pins. You lose the watch history recorded after the upgrade. The Job keeps that snapshot
  until the next change of the Jellyfin image, a rebuild of the same version included.
- **A full library scan is required after the upgrade.** 12.0 removes alternate versions that
  were merged automatically, and the scan restores them. The first scan takes much longer than
  usual.
- **Legacy authorization is off.** The `X-Emby-Token`, `X-MediaBrowser-Token` and
  `X-Emby-Authorization` headers, the `api_key` query parameter and the `/emby/*` routes do not
  work. A client sends `Authorization: MediaBrowser Token="<key>"` or `?ApiKey=`.

No way back to 10.11 keeps the library database: no 10.11 snapshot or backup of it exists.

## The two installed plugins

- **`jellyfin-ani-sync`** sends watch status to AniList and never a score, so a rating you set by
  hand on AniList stays.
- **Intro Skipper** draws no UI. It publishes timestamps through Jellyfin's Media Segments API,
  and each client shows the skip button.

A `python` init container installs each one into `/config/data/plugins`. The two differ in two
ways:

- Intro Skipper releases per Jellyfin family: the repository tags `10.11/v…` and `12.0/v…` side
  by side. Every Jellyfin 12 build ships on `12.0/` while its `targetAbi` climbs.
- Its zip holds only `IntroSkipper.dll`, so the init container writes `meta.json`. Without it
  Jellyfin invents one from the directory name.

The two installers are separate scripts on purpose. Their tests look for literal text in them, so
fold them into a loop only if you replace those assertions with ones that still fail on a wrong
pin.

--8<-- "assets/generated/fragments/jellyfin-plugin-pins.md"

## Every plugin the pod loads

The image bundles `AudioDB`, `ListenBrainz Similarity Provider`, `MusicBrainz`, `OMDb`,
`Studio Images` and `TMDb`. They move with
the image and need no pin. To list what the pod loads, read its log:

```
kubectl -n homelab logs <pod> -c jellyfin | grep 'Loaded plugin:'
```

Every plugin in that list is named in Git. Plugin configuration is not: it lives under
`configurations/` in the plugins directory on the `jellyfin-config` claim.

## How the installers sweep and hold plugin versions

`sweep-unlisted-plugins` runs before the installers and removes every plugin this role does not
install. Dropping an installer is not a removal, because the plugin stays on the claim and
Jellyfin scans that directory at every start. The sweep matches names, and it never touches
`configurations/`. A plugin you install from the dashboard therefore does not survive a restart.

Each installer also holds its own version at every start:

- It downloads the pinned version first, so a failed install leaves the working one in place.
- It then removes every other `<Name>_*` directory, such as a newer one that Jellyfin's
  `Update Plugins` task downloaded.
- It sets `autoUpdate: false` in the plugin's `meta.json`, which otherwise defaults to true.

## Removed plugins

| Plugin | Removed | Why |
|---|---|---|
| Trakt | 2026-09-10 | The operator asked, before it was ever authorised |
| SSO-Auth | 2026-09-10 | No Jellyfin 12 build |
| Media Cleaner | 2026-12-17 | Maintainerr does the same job |
| Webhook | 2026-12-25 | Nothing in this repo reads its events |
| Merge Versions | 2026-12-25 | Radarr keeps one file per movie |

- **The public route has only Jellyfin's local accounts**, because SSO-Auth is gone. The operator
  declined to put Authelia in front of it, because native clients cannot complete a browser
  login. Raising that again is a decision, not a fix.
- **Before you reinstall Trakt**, read its write-back analysis in Git history
  (`git log -S 'SyncFromTraktTask' -- k8s/roles/jellyfin/CLAUDE.md`). It has a task that can
  clear watch state. A newer release may differ.
- **Only Maintainerr deletes library media** (`k8s/roles/maintainerr/CLAUDE.md`). A plugin that
  deletes is a decision.
- **The settings of a removed plugin stay** in `configurations/`. To bring one back, restore its
  installer, its `KEEP` name and its pins from Git history
  (`git log --diff-filter=D -- k8s/roles/jellyfin/templates/config/`), and it reads them again.

## Why the snapshot cap is 16 GiB and deliberately loose

Longhorn accepts no cap smaller than twice the volume's size, and a full cap refuses a new
snapshot rather than pruning an old one. The role doc has the rules. About 1.9 GiB of snapshots
sat against the cap on 2026-09-10.

The cap can still fill over a long time. The copy from before the last image change has no age
limit, and it grows while Jellyfin stays on one image. The operator accepted that on 2026-12-24.
When the cap fills, `jellyfin-snapshot` fails and names the numbers. To clear it:

1. Delete one of the volume's snapshots.
1. Delete the failed Job. Flux creates it again.

Both deletes are operator-only.

## Transcoding settings

The transcoding settings are in `/config/encoding.xml`, dashboard state on the `jellyfin-config`
claim. B2 backs the claim up weekly, so a restore brings them back as of the last run. This
section is the written copy. The repo does not template the file, because a template would revert
every dashboard change.

As of 2026-12-10, from the `ffmpeg` command lines in the homelab Loki:

- **Hardware acceleration:** VAAPI on `/dev/dri/renderD128`, the AMD GPU. A video transcode
  encodes with `av1_vaapi` or `h264_vaapi` at `-rc_mode VBR`, and most are AV1 (read on
  2026-12-28). Most also decode in hardware (`-hwaccel vaapi`).
- **Filter device:** Vulkan. Subtitle burn-in and tone mapping run through `libplacebo`, then
  map back to VAAPI for the encode.
- **Tone mapping:** on, through `libplacebo` with `tonemapping=bt.2390` and `peak_detect=0`. An
  HDR10 source (`bt2020`, `smpte2084`) is mapped to BT.709.
- **VPP tone mapping:** off. It is Intel's filter, and the AMD driver has no HDR processing for
  `tonemap_vaapi`.

The operator turned these two on in the dashboard on 2026-12-28. No command line shows them:

- **Throttle Transcodes and Delete segments.** A transcode then keeps only the part near the
  playback position, so one long film cannot fill the scratch space.

To read the first list again, query
`{namespace="homelab",container="jellyfin"} |~ "TranscodeManager: /usr"`.

No session can read `encoding.xml`. Transcode throttling and segment deletion are both off, as
inferred from the logs on 2026-12-28: `ffmpeg` runs to the end of a file without pausing, and no
video copy carries `-readrate`. The hardware-decode codec list is not written down. Read all
three under Dashboard > Playback > Transcoding.

## What the verify Jobs check

`k8s/roles/jellyfin/builder.py:verify_job` runs `files/jellyfin_verify.py`, which makes two
checks. The render node opens. The library sits at the depth Jellyfin's database expects, with a
readable file.

The Job's pod is built like Jellyfin's: the same device request, render group, PUID and both
read-only `media-data` mounts. It checks that wiring, not the live pod. It dials no Service and no
API, so it needs no NetworkPolicy entry and no Role.

No Job checks the VAAPI encode or HDR tone mapping. The Job image has no `ffmpeg`, and Jobs here
may not spawn a process or open a socket. The operator ruled that both checks are dropped.

`k8s/roles/jellyfin/builder.py:snapshot_cap_job` sets the snapshot cap. Every change that rolls
Jellyfin renames both Jobs, so Flux runs them again.

## Why it works this way

- **2026-12-03.** The cast photos in `/config/data/metadata/People` were 245 MB of the claim's
  410 MB, and Jellyfin can download them again. The operator ruled that they leave backup. They
  live on a `media-data` subPath, and a restore of `jellyfin-config` brings none back.
