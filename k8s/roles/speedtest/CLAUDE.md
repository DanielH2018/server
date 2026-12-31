# speedtest — speedtest-tracker

`linuxserver/speedtest-tracker` (`speedtest_k8s_image` in
`k8s/roles/speedtest/defaults/main.yml`), a periodic self-hosted speed test with history. See
repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=speedtest` gates the rollout
- **Image:** `lscr.io/linuxserver/speedtest-tracker` (`speedtest_k8s_image`)
- **Route:** `speedtest.local.<domain>` (LAN only), Authelia one_factor
- **Claim:** `speedtest-config` (no backup (StorageClass longhorn-nobackup))
<!-- /generated_from -->

- **`speedtest-config` is `longhorn-nobackup`**, 1Gi. `/config` holds a real
  `database.sqlite`, but its Laravel `APP_KEY` lives in SOPS so a rebuilt instance still
  starts. Losing the volume loses history, the app's API tokens and its Prometheus switch.
- Flux applies this tag only after the authelia and traefik Kustomizations are Ready. The
  Deployment is `Recreate`, so a change that rolls it takes the service down briefly.
- **The `speedtest-snapshot` Job snapshots `speedtest-config` before each revision applies**.
  The speedtest Kustomization depends on `speedtest-snapshot`, so a revision applies
  only after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. The
  snapshot is Longhorn-local, because the claim is `longhorn-nobackup`. A failed revision that
  changes speedtest writes the stateful hold, and `promote` does not reset `prod`. Nothing
  reverts the claim on its own: the operator follows the revert runbook in
  `docs/recovery/drills/volume-snapshot-drills.md`. `k8s_autodeploy: true` still lets Renovate automerge the
  image bump. The revert drill breaks speedtest on purpose.
- **The APP_KEY Secret substitutes from `homelab-cluster-vars`.** `speedtest_app_key` is a
  `${<key>}` placeholder in the published render. Flux substitutes the value from the
  `homelab-cluster-vars` Secret. The Kustomization depends on `cluster-vars`, so a rotated
  value is live before speedtest reconciles, and the restart checksum rolls the pod.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
- **The results page needs no app login** (`PUBLIC_DASHBOARD` in
  `k8s/roles/speedtest/builder.py:deployment`). `/admin` still asks for the app's own login, and
  Authelia gates the whole route.
- **`ADMIN_EMAIL` and `ADMIN_PASSWORD` seed the first admin only.** They come from the SOPS keys
  `speedtest_admin_email` and `speedtest_admin_password`, and the app reads them when it
  creates the admin in an empty database. A rebuilt instance therefore comes back with the same
  login, and a live database ignores a changed value. Changing the live password is a UI action.
- **Its snapshot and rollout.** The `speedtest-snapshot` Job takes the pre-apply snapshot,
  and the Kustomization's `wait` holds the rollout.
- **REQUIRED one-time post-deploy step:** log in on the LAN name, which *Route* above gives, open
  **Settings -> Data Integration**, and turn on **Prometheus**. Without this the
  `speedtest` scrape job in observability's `k8s/roles/observability/templates/config/prometheus.yml.j2` returns 404 forever — see
  below for why this cannot be set any other way.
- **On a rebuilt volume, create the API token again.** Create one at `/admin/api-tokens` with
  **Read Results**, and store it as `speedtest_api_token` with the `add-secret` skill.
  homepage's widget sends that token.

## The root filesystem is read-only, and abc runs as uid 911

- **The container runs with `readOnlyRootFilesystem: true`.** The LSIO init detects the
  read-only root and skips its writes outside `/config` and `/run`. `/run` is a Memory
  emptyDir. `/tmp` is a disk emptyDir that holds nginx's temp paths, which
  `/config/nginx/nginx.conf` points there. Any other path a new image version writes needs its
  own emptyDir.
- **Laravel's two writable trees are seeded emptyDirs.** The init's `artisan optimize`,
  `migrate` and log symlink write into `/app/www/storage` and `/app/www/bootstrap/cache`.
  The `seed-laravel-dirs` init container
  (`scripts/renderer/builders/workload.py:seed_from_image_init`) copies each tree from the
  image first, so the directories Laravel expects exist.
- **`DB_DATABASE` names `/config/database.sqlite`.** Without it the init symlinks the database
  into `/app/www/database`, which the read-only root refuses, and Laravel opens a missing file.
- **abc keeps the image's uid 911, and `/config` is owned by 911.** On a read-only root the
  init skips the `usermod` that applies `PUID` and `PGID`, then re-owns `/config` to abc. The
  `PUID` and `PGID` env therefore has no effect; `lsio_env` stays for `TZ`. A writable root
  would chown `/config` back to the estate uid on its next start.
- **Cron runs from the image's `/etc/crontabs/abc`.** The init cannot install a crontab on the
  read-only root, and the image ships none under `/defaults/crontabs`, so the baked crontab's
  per-minute `artisan schedule:run` is what fires `SPEEDTEST_SCHEDULE`. A ready pod does not
  show the scheduler works: a new result at the next scheduled tick does.

## `SpeedtestDegraded` follows the schedule, in Central time

The tests run at 06:07, 12:07, 18:07 and 21:07 (`SPEEDTEST_SCHEDULE`), which the app reads in
`DISPLAY_TIMEZONE`. Move the windows in `bridge-exporter.yaml` when you move a time.

- **A result id that holds for 17h** warns: the two longest gaps are 15h, so one missed run is quiet.
  A failed run gets an id too, but no speed figure, so a second arm warns when 17h hold no figure.
- **The speed floors read 10h**, which is longer than the 9h night gap, so at least two results must
  be slow. The floors are 100 Mbps down and 5 Mbps up; on the pinned server 41671 the median download
  is 869 Mbps.

## Notable

- The image is pinned `<version>@sha256` rather than a bare digest, deliberately
  (`speedtest_k8s_image` in `k8s/roles/speedtest/defaults/main.yml`): the digest pins, the
  version tag puts the version in a Renovate PR's title, and a bare `@sha256` pin would
  freeze with no update signal.

- **The Prometheus scrape needs the manual UI toggle above, because upstream has no setting
  for it outside the UI.** Check again after a major version bump. The image exposes
  `/prometheus` (`speedtest_tracker_result_id`, `_download_bits`, `_upload_bits` and more,
  labeled by server and ISP), scraped by the `speedtest` job that observability's
  `prometheus.yml.j2` derives from the `metrics` item on this role's `containers_list` entry
  (`scripts/renderer/template_filters/scrape_jobs.py:scrape_jobs`). `SpeedtestDegraded` and
  homepage read it.

  Until the toggle is flipped, the scrape target 404s and reads `up == 0` — loud, not a
  silently-missing series. `prometheus_allowed_ips` can stay empty: blank means "allow
  any caller", so the in-cluster scrape needs no IP entered once the toggle is on.
