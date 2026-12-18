# sonarr — TV library management (\*arr)

Sonarr with an exportarr metrics sidecar, on an image that carries the striptracks mod
(`k8s/roles/sonarr/templates/Dockerfile.j2`). Shares the `media-data`
RWX volume with the rest of the \*arr stack
(`k8s/roles/sonarr/defaults/main.yml:sonarr_k8s_media_claim`). See repo-root `CLAUDE.md` for shared
conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=sonarr` gates the rollout
- **Images:** `ghcr.io/danielh2018/sonarr` (`sonarr_k8s_image`), `ghcr.io/onedr0p/exportarr`
  (`sonarr_k8s_exportarr_image`)
- **Route:** `sonarr.<domain>` · `sonarr.local.<domain>`, Authelia one_factor
- **Claims:** `sonarr-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **`sonarr-config`** (2Gi, `longhorn`, backed up) holds the library DB and absolute
  root-folder paths; `media-data` is the shared claim (mounted, not owned).
- **Flux applies it.** Its
  `containers_list` entry is in `k8s/services.yml`, so nothing applies it by hand, and a merged change
  reaches the cluster when `promote` publishes and verifies the next bundle. Its image-bump PRs
  therefore draw no `land-wait` and no `probe.py health` run. authelia, media-volume and traefik
  are flux-owned too, so the Kustomization lists them in `dependsOn`, and Flux applies this tag
  only after their Kustomizations are Ready. The Deployment is `Recreate`, so a change that rolls
  it takes the service down briefly.
- **The `sonarr-snapshot` Job snapshots `sonarr-config` before each revision applies**.
  The sonarr Kustomization depends on `sonarr-snapshot`, so a revision applies only
  after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. A failed
  revision that changes sonarr writes the stateful hold, and `promote` does not reset `prod`,
  because the failed image may already have migrated the database. Nothing reverts the claim
  on its own: the operator follows the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
- **The Sonarr pin is the v5 beta, and its bumps are never automerged.** LinuxServer publishes
  v5 as `develop-5.0.0.N-lsNN`. A renovate.json rule matches only that channel and major, so a
  v4 tag is never offered, and a bump waits for a tick on the dependency dashboard.
  `k8s_autodeploy: true` governs the role's other pins. *Rolling back Sonarr* below has the way
  back to v4, which needs the volume as well as the image.
- **`media-data` is neither snapshotted nor reverted** (`k8s_autodeploy_unreverted_claims`). A
  revert can desync import/rename history from files left in place, recoverable by a library
  rescan.
- **Its snapshot and checks.** The `sonarr-snapshot` Job takes the pre-apply snapshot, and
  the Kustomization's `wait` holds the rollout. The `sonarr-verify` Job runs the library
  reads. arr-notification's seed Job beside it declares the Discord notification
  (*Notable*). The builder's two `role_file` reads of arr-notification are what make sonarr
  a caller of that role in `scripts/lib/k8s_role_callers.py:role_callers`.

## Notable

- `sonarr_k8s_log_level: info` / `rotate: "10"` overrides upstream's debug-level default
  on purpose: Longhorn backs up allocated blocks, and a directory that rewrites 50MB of
  debug logs in a rolling window ships that churn forever.
- The exportarr sidecar's image tag is pinned in this role's own `defaults/main.yml`
  (not `group_vars`, so Renovate's k8s-images manager can see it) and kept in lockstep
  with radarr and prowlarr's copies by
  `tests/services/scraping/test_exportarr_sidecars.py::test_the_image_pins_stay_in_lockstep`.
- Sonarr is the only *arr whose sidecar gets `--enable-additional-metrics`
  (`additional_metrics=True` on `scripts/renderer/builders/servarr.py:exportarr`). The flag turns on the episode
  collector that publishes `sonarr_episode_monitored_total`, `_unmonitored_total` and
  `_quality_total`. It costs two extra Sonarr API calls per series per scrape, so the
  parameter exists to keep it off radarr and prowlarr, whose collectors have no block behind
  it. `test_only_sonarr_enables_the_additional_metrics_collector` asserts both halves.
- **`builder.py` renders the role, and it has no manifest or verify template**
  (`docs/deploy/homelab-render.md`, *A role's builder*). `manifests(ctx)` writes the
  Deployment, the routes, the caller fence and the Service, and `verify(ctx)` writes the
  Jobs of `sonarr-verify`. The claim and the `sonarr-exportarr` Secret come from
  `k8s_claims` and `render_secrets` in `defaults/main.yml`. A manifest carries no comment, so
  each reason and each `DECIDED:` note sits in `builder.py` beside its field.
- **The Deployment is one call to a shared shape.** The body the \*arr apps share is
  `scripts/renderer/builders/servarr.py:deployment`, which radarr and lidarr call too.
  `additional_metrics` and `allowed_hosts_extra` are sonarr's alone.
- **The root filesystem is read-only, for all three apps on the shared shape, and each
  role builds its image.** On a read-only root the LinuxServer init skips the `usermod` that
  applies `PUID`, and every `DOCKER_MODS` entry. The show folders on `media-data` are owned by
  the estate uid with mode 2755, so the app must run as that uid to import into them. Each
  role's `templates/Dockerfile.j2` therefore sets abc's uid and gid from the estate's `puid`
  and `pgid` at build time, as bazarr's does. sonarr's and radarr's also copy striptracks'
  scripts to `/usr/local/bin` from the pinned `ghcr.io/linuxserver/mods:radarr-striptracks`
  stage and install `mkvtoolnix` and `sqlite`, the packages the mod's init would add. The app's
  Custom Script connection names that path. Only the scripts are copied: the mod's s6 oneshot
  chowns and chmods them at start, which a read-only root refuses. `/run` is a Memory emptyDir
  and `/tmp` a disk emptyDir. `TMPDIR` names `/tmp`, because the image's `/run/<app>-temp`
  sits on the 64Mi `/run` and the scheduled backup copies the whole database there.
  `tests/services/apps/test_arr_apps_run_read_only.py` holds these properties. Changing
  the estate's ids takes an image rebuild, which a content-tag change triggers.
- **`builder.py:verify_job` is sonarr's verify Job, which proves the library loaded.**
  A running pod alone proves nothing about a broken import. The renderer emits the Job into
  `sonarr-verify`, which Flux applies once `sonarr` is Ready. It runs `files/sonarr_verify.py`,
  which reads the root folders and the series through the Service's cluster name, not the
  ingress, which Authelia would intercept. Every root folder must be accessible under `/data/`,
  and the series must measure files through the mount. A third check
  (`k8s/roles/sonarr/files/sonarr_verify.py:check_maintainerr`) sends
  Maintainerr's reads and fails when an answer lacks a field Maintainerr reads, because
  Maintainerr acts on its collections through the V3 API of a v5 beta. It sends none of
  Maintainerr's writes. A bump that fails it is a
  failed sonarr revision, so it holds like any other. Its first connection goes through the
  `flux_job_connect` helper. It reads the key from the `sonarr-exportarr` Secret; the
  `DECIDED:` note in `builder.py` says why. Its pod carries `app: sonarr-verify`, which
  sonarr's `netpol_from` lists, so the fence admits it. `tests/test_sonarr_verify.py`
  renders the directory and runs the rendered script against a
  fixture API. `notification.yaml` beside it is arr-notification's seed Job, which shares
  the directory, the ServiceAccount and the pod label; `k8s/roles/arr-notification/CLAUDE.md`
  has its design.
- **Sonarr answers 400 to a Host header outside its Allowed Hosts list.**
  `scripts/renderer/builders/servarr.py:allowed_hosts_env` derives the list from the Service and the routes,
  plus `sonarr_k8s_cluster_ip`, which fake-remux calls as Host. A new caller by IP adds its
  address to `allowed_hosts_extra` in `builder.py`. The probes send
  `Host: localhost`, which Sonarr always admits. `probe.py arr` and postflight reach the
  ClusterIP under the Service's cluster name through a `--resolve` pin
  (`scripts/diagnostics/probe_lib/health_docker.py:service_name_pin`).
- **The air-date Release Profile rejects fakes that race the real release.**
  `builder.py:release_profile_job` is a seed Job in `sonarr-verify` that declares a
  Sonarr Release Profile with the air-date restriction on. Sonarr then rejects a release whose
  indexer publish date is more than `sonarr_k8s_air_date_grace_hours` before its episode airs,
  and an episode with no air date. Series of a type in
  `k8s/roles/sonarr/defaults/main.yml:sonarr_k8s_air_date_excluded_series_types` are exempt,
  as are series tagged with a `sonarr_k8s_air_date_excluded_tags` entry.
  `files/seed_sonarr_release_profile.py` has the rule and why anime is excluded.
  - **A series type is exempted through a tag.** A Release Profile excludes only by tag, so
    the seed declares an Auto Tagging rule that adds a tag named after the type to every
    series of that type, and excludes that tag. Sonarr applies a rule when it adds or
    refreshes a series, so the seed starts a refresh whenever it writes a rule. The rule
    never removes the tag.
  - **The seed owns the profile, not configarr.** configarr refuses a negative grace; the
    `DECIDED:` note in `builder.py` says what adding `release_profiles` to configarr would do.
  - **It writes through the v5 API.** A profile written through v3 never applies; the
    script's docstring says why.
  - **To exempt a series**, create a tag in Sonarr, add it to
    `sonarr_k8s_air_date_excluded_tags`, tag the series and deploy. A rejected release shows on the episode's interactive search
    with the air-date reason.
- **The rollout budget is 360s.** It is sized from boots measured on 2026-12-17, with a
  margin for a migration boot; the comment beside the value has the sum.
  `k8s/roles/sonarr/defaults/main.yml:manifests_rollout_timeout` is the
  one place that budget is written, as a literal role default because the renderer reads Flux's
  `timeout` only from one. The Deployment's `progressDeadlineSeconds` reads it through
  `sonarr_k8s_rollout_timeout`. The deadline has to move with the budget: a budget above the
  600s Kubernetes default would otherwise fail at that default whatever the wait allows.

## Rolling back Sonarr

Sonarr v5 migrates the database one way: migration 207 moves the size limits into the quality
profiles and drops their old columns. A rollback to v4 therefore puts back the volume and the
image together. Every step is operator-only.

1. Suspend `sonarr-snapshot`, then `sonarr`, with the command in step 1 of
   `docs/recovery/drills/volume-snapshot-drills.md`, *Branch 1*. On a stateful hold, follow that runbook
   instead of the steps below.

2. Take the digest8 from the pre-v5 snapshot's name. The move to v5 applied
   behind `autodeploy-sonarr-978c1de9-config-20261125215041`, so its digest8 is
   `978c1de9`. List the names with
   `kubectl -n longhorn-system get snapshots.longhorn.io | grep autodeploy-sonarr`. The Job
   keeps the newest three, so three later sonarr revisions prune it.

3. Revert the volume. Drop `--apply` first to see which snapshot the run names:

    ```bash
    sudo .venv/bin/python -B scripts/backup/volume_revert.py --service sonarr --namespace homelab \
      --sha <digest8> --claim sonarr-config --apply
    ```

4. Land a revert of the pin to `4.0.20.3014-ls329`
   (`sha256:44b06045a98bc1f237b9ffefc4b28dab64cb29305e4a2a94875ae93b5224e4cc`), with the
   renovate.json rule reverted too.

5. Once `homelab` holds that revision, resume `sonarr-snapshot`, then `sonarr`.

If the snapshot is gone, restore the last B2 weekly backup taken before v5
(`backup-656b27f018934d75`) instead; its age is the data lost. Sonarr's own
zips under `/config/Backups` sit on the same volume, so they cover a bad database but not a
lost volume. A v4 zip there restores through Sonarr's UI only on a v4 image.
