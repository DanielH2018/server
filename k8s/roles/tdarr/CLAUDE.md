# tdarr — hardware-accelerated media transcoding

Tdarr, transcoding through the node's AMD VAAPI device (`devic.es/dri`,
`k8s/roles/tdarr/defaults/main.yml:tdarr_k8s_dri_resource`, advertised by
`k8s/roles/dri-device-plugin/`). See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=tdarr` gates the rollout
- **Image:** `ghcr.io/haveagitgat/tdarr` (`tdarr_k8s_image`)
- **Route:** `tdarr.<domain>` · `tdarr.local.<domain>`, Authelia one_factor
- **Claims:** `tdarr-server` (weekly -> B2 (default target)), `tdarr-configs` (weekly -> B2
  (default target)), `media-data` (not Longhorn (media-local))
<!-- /generated_from -->

- **`tdarr-server`** (3Gi, `longhorn`, backed up — the 204MB library/transcode
  DB) and `tdarr-configs` (1Gi, `longhorn` — flow/plugin definitions), kept separate so
  the server DB's churn doesn't drag `logs/`/`transcode_cache/` onto Longhorn
  (`k8s/roles/tdarr/defaults/main.yml:tdarr_k8s_server_size`,
  `k8s/roles/tdarr/defaults/main.yml:tdarr_k8s_configs_size`,
  `k8s/roles/tdarr/defaults/main.yml:tdarr_k8s_storage_class`). Also
  mounts the shared `media-data` RWX volume, **read-write** — the one media consumer
  that rewrites library files in place (`k8s/roles/tdarr/templates/deployment.yaml.j2`).
- **The snapshot/revert machinery works here, but a revert can't undo a completed transcode**: it rewrites the untranscoded original on
  `media-data`, which is not reverted (`k8s/roles/tdarr/defaults/main.yml:k8s_autodeploy_snapshot_pvcs`).
  Two claims also mean a failed deploy can revert them to different points in time. Full
  reasoning in `k8s/roles/tdarr/defaults/main.yml:k8s_autodeploy_reason`.

## Notable

- **The image pin carries a version tag, so a major release reads as one.** Upstream tags
  every release on ghcr.io, and the `:latest` digest pin it replaced hid Tdarr v3 inside a
  bare digest bump. A version bump is still a manual landing: the denylist keeps
  Renovate's automerge off.
- **The Deployment pins the engine to Rust and Tdarr's own auth off.** A 2.x server picks its
  engine from upstream on every start. The Rust engine migrated the library DB out of the
  NodeJS engine's `DB2/` tree, so NodeJS would read state from before the move. The engine
  pin is what makes a rollback to a 2.x tag safe.
  Tdarr's auth stays off because Authelia is the login; 3.x would otherwise turn it on for a
  fresh `tdarr-configs` claim. The reasoning sits beside both env entries in
  `templates/deployment.yaml.j2`.
- `tdarr_k8s_server_port` (8266, the internal-node control channel) is deliberately
  **not** in the Service — exposing it would publish an unauthenticated channel for a
  process that rewrites media.
- **Flux applies it.** `promote` publishes it. Its checks run in three places, each on every roll:
  - `tdarr-prepull` pulls the image onto the node before `tdarr` applies;
  - the Deployment's `vaapi-encode` initContainer runs the encode;
  - the `tdarr-verify` Job proves the render node opens and the library is writable.
- **`templates/verify/` is the `tdarr-verify` Job.** The renderer emits it once the `tdarr`
  Kustomization reads Ready. The Job runs `files/tdarr_verify.py`, which makes two checks: the
  render node opens, and the library is writable. Its
  pod is built like tdarr's, with the same device request, render group, PUID and `media-data`
  subPath, so it checks that wiring and not the live pod. Its spec embeds a digest of tdarr's
  rendered Deployment, so every change that rolls tdarr renames the Job and Flux runs it again.
  The VAAPI encode through tdarr's own ffmpeg has no Job form, because the Job image has no
  ffmpeg and the Job census forbids spawning a process and opening a socket.
  `tests/test_tdarr_verify.py` renders the role and runs the Job census over the Job.
- **The VAAPI encode is the Deployment's `vaapi-encode` initContainer.** It
  runs tdarr's own ffmpeg in tdarr's image, as tdarr's PUID, with the same device request, so
  a broken driver or ffmpeg build keeps tdarr from starting. A failed encode holds the pod in
  Init, so the `tdarr` Kustomization fails its health check at the timeout; read the init
  container's log for the ffmpeg error.
- **The rollout budget is the 600s default.** The literal
  `k8s/roles/tdarr/defaults/main.yml:manifests_rollout_timeout` is Flux's `timeout`,
  and the template's `progressDeadlineSeconds` reads it through `tdarr_k8s_rollout_timeout`,
  so the deadline moves with the wait. A cold pull of the 1432 MiB image took 25m37s on
  2026-10-08;
  `tdarr-prepull`, below, keeps that pull out of the rollout budget.
- **`tdarr-prepull` pulls the image before the Recreate.** `Recreate` stops the old pod
  first, so without the pre-pull tdarr is down for the whole 25-minute pull. The renderer adds
  the Kustomization because `k8s/roles/tdarr/defaults/main.yml:flux_prepull_timeout`
  is set (`scripts/renderer/renderer_lib/prepull.py`), and `tdarr` depends on it. Its Job
  copies the Deployment's placement. That is why the Deployment carries a required node
  affinity to `k8s_primary_node`, the node the `media-data` PV already pins it to: the
  renderer refuses a pre-pull for a workload that names no node.
  The `tdarr-prepull-lands-on-the-media-node` row of `tests/k8s/rendered_properties/test_rendered_properties.py`
  holds the Job's node, and `tests/services/media/test_media_volume_pins_tdarrs_claim.py` the PV's.

## Library, flow and worker settings are UI state; `files/flow-*.json` records them

Tdarr keeps its libraries, flows and worker counts in the database on `tdarr-server` and
`tdarr-configs`, so nothing in git applies them. The files below record them. After a change in
the UI, export the flow again and update the file and this section in the same PR.

- **Flows.** `k8s/roles/tdarr/files/flow-0.json` and `k8s/roles/tdarr/files/flow-1.json` are
  the Tdarr exports. Both run the same five steps: Input File, the community plugin
  `Tdarr_Plugin_lmg1_Reorder_Streams`, `Tdarr_Plugin_bsh1_Boosh_FFMPEG_QSV_HEVC` (`enable_10bit`
  and `force_conform` on), `Tdarr_Plugin_a9he_New_file_size_check`, then Replace Original File.
  They differ only in their ids and node positions.
- **Libraries.** Movies is library 1, reads `/media/movies` and runs Flow 0. TV is library 2,
  reads `/media/tv` and runs Flow 1. Both hold the same Source settings:
  - Process Library, Transcodes and Health Checks are on.
  - Scan on Start is on and Hourly Scan is off.
  - File scanner threads is 2, and Hold Files After Scanning is off.
  - Folder Watch is on with a 30 s scan interval, and Use File System Events is off.
  - FFprobe, ExifTool and MediaInfo are on, and Closed Captions and Directory Library are off.
- **Workers.** The one node, `daniel-box`, runs one worker each of Transcode CPU, Transcode
  GPU, Health Check CPU and Health Check GPU. A node restart can show them at 0 until the
  operator sets them again.
- **A flow replaces the original file.** The Replace Original File step rewrites the media in
  place, and a revert of `tdarr-server` cannot restore it.
