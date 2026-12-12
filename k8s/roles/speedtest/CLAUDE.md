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
  works — losing the volume loses history, not function.
- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand, and a merged change reaches the cluster when
  `promote` publishes and verifies the next bundle. Its image-bump PRs therefore draw no
  `land-wait` and no `probe.py health` run. authelia and traefik are flux-owned too, so the
  Kustomization lists them in `dependsOn`, and Flux applies this tag only after their
  Kustomizations are Ready. The Deployment is `Recreate`, so a change that rolls it takes the
  service down briefly.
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
  `homelab-cluster-vars` Secret, which it decrypts from `secrets/cluster-vars.sops.env`.
  The Kustomization depends on `cluster-vars`, so a rotated value is live before speedtest
  reconciles. A rotation reaches the cluster only through `cluster_vars.py write`, which the
  operator runs after a hand rotation and the rotation cron runs after it rotates an
  `auto`-tier key. The renderer stamps a restart checksum on the Deployment, so a changed
  value rolls the pod.
- **`ADMIN_EMAIL` and `ADMIN_PASSWORD` seed the first admin only.** They come from the SOPS keys
  `speedtest_admin_email` and `speedtest_admin_password`, and the app reads them when it
  creates the admin in an empty database. A rebuilt instance therefore comes back with the same
  login, and a live database ignores a changed value. Changing the live password is a UI action.
- **Its snapshot and rollout.** The `speedtest-snapshot` Job takes the pre-apply snapshot,
  and the Kustomization's `wait` holds the rollout.
- **REQUIRED one-time post-deploy step:** log in at `speedtest.local.<domain>`, open
  **Settings -> Data Integration**, and turn on **Prometheus**. Without this the
  `speedtest` scrape job in observability's `k8s/roles/observability/templates/config/prometheus.yml.j2` returns 404 forever — see
  below for why this cannot be set any other way.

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

## Notable

- The image is pinned `<version>@sha256` rather than a bare digest, deliberately
  (`speedtest_k8s_image` in `k8s/roles/speedtest/defaults/main.yml`): the digest pins, the
  version tag puts the version in a Renovate PR's title, and a bare `@sha256` pin would
  freeze with no update signal.

- **The Prometheus scrape needs the manual UI toggle above — there is no declarative
  alternative in upstream v1.14.7 (LSIO ls166), the build last checked; re-check after a major bump.** monitor-bridge's `speedtest` check
  (`k8s/roles/monitor-bridge/files/checks/host_edge.py:check_speedtest`) reads the app's REST API and exports an up/down verdict, not the speed — a
  degradation (a 78.8 Mbps download, itself below the worst-ever
  119 Mbps this pinned server had returned) had no history. The image natively exposes
  `/prometheus` (`speedtest_tracker_download_bits`, `_upload_bits`, `_ping_ms`, etc.,
  labeled by server/ISP), scraped by the `speedtest` job that observability's
  `prometheus.yml.j2` derives from the `metrics` item on this role's `containers_list` entry
  (`scripts/renderer/template_filters/scrape_jobs.py:scrape_jobs`).

  The build last checked is upstream `alexjustesen/speedtest-tracker`
  tag `v1.14.7`, LSIO build `ls166` (confirmed via the image's
  `org.opencontainers.image.version` label, not inferred from the tag string). At that
  exact tag: `config/settings.php` sets `default_repository => database` with no env
  override wired in; `app/Settings/DataIntegrationSettings.php` has no `env()` calls;
  the `prometheus_enabled` migration hardcodes its `false` default rather than reading
  one; `MetricsController::__invoke()` gates on `$this->settings->prometheus_enabled`
  with no query-param or header bypass; and no artisan command in the app touches
  `prometheus_enabled` (a repo-wide code search for the string turns up only the UI
  page, the controller, the settings class and its migration/tests). The LSIO wrapper's
  `init-speedtest-tracker-config` script (same file, byte-identical, at both `main` and
  the pinned commit) seeds `DB_CONNECTION`, `APP_KEY` and migrations from env — nothing
  Prometheus-related. This role has no precedent for seeding an app's DB-backed setting
  either, unlike
  `SPEEDTEST_SCHEDULE` and the other `SPEEDTEST_*` env vars in
  `k8s/roles/speedtest/builder.py:deployment`, which the app *does* read directly.

  Until the toggle is flipped, the scrape target 404s and reads `up == 0` — loud, not a
  silently-missing series. `prometheus_allowed_ips` can stay empty: blank means "allow
  any caller", so the in-cluster scrape needs no IP entered once the toggle is on.
