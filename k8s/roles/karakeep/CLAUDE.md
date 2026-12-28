# karakeep — bookmark archiving, with a search index and an AI tagger

Karakeep (the app), a `karakeep-chrome` headless-shell Deployment for page snapshots
(`k8s/roles/karakeep/builder.py:chrome_deployment`), a
Meilisearch Deployment for search (`k8s/roles/karakeep/builder.py:meilisearch_deployment`),
and a `time-tagger` Deployment that calls the app's API on a
loop to auto-tag bookmarks
(`k8s/roles/karakeep/builder.py:DECIDED: a plain (non-subPath) ConfigMap mount under a re-exec loop`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=karakeep` gates the rollout
- **Images:** `ghcr.io/danielh2018/karakeep` (built here), `ghcr.io/karakeep-app/karakeep`
  (`karakeep_k8s_image`), `ghcr.io/karakeep-app/karakeep-chrome` (`karakeep_k8s_chrome_image`),
  `getmeili/meilisearch` (`karakeep_k8s_meili_image`)
- **Route:** `karakeep.<domain>` · `karakeep.local.<domain>`, Authelia one_factor, not on
  public /api/trpc/, /api/assets, /api/health
- **Claims:** `karakeep-meili` (no backup (StorageClass longhorn-nobackup)), `karakeep-data`
  (weekly -> B2 (default target))
<!-- /generated_from -->

- `k8s_autodeploy: false` stops Renovate's automerge of a pin bump.

## The Authelia bypass: public API paths only, `/api/auth/*` stays behind it

- **The bypass covers `/api/trpc/`, `/api/assets` and `/api/health`.** The browser extension
  and mobile app use Bearer tokens and cannot pass 2FA. `/api/health` returns a constant body
  for the mobile app's connection test. `/api/version` stays behind Authelia.
- **The REST API, `/api/v1/`, stays behind Authelia on both names.** Its callers are
  workloads that reach `http://karakeep:3000` inside the cluster: the archive pruner, the
  time tagger and FreshRSS's Karakeep button. A Bearer-key client outside the cluster
  gets Authelia's redirect.
- **The `/api/trpc/` bypass reaches `apiKeys.exchange`, which trades a password for an API
  key.** The app's limit on it keys on the client address only because `TRUSTED_PROXIES`
  lists `cloudflare_ips` (`k8s/roles/karakeep/builder.py:deployment`). Without that list,
  each Cloudflare edge address is one shared bucket.
- **`/api/auth/*` stays behind Authelia on both names.** A bypass of all of `/api/` would put
  the app password alone in front of next-auth's login on the internet.
- **The `.local` monitoring route bypasses only `/api/v1/users/me/stats`**, the one path
  homepage's widget reads.
- **On the `.local` name, `/api/assets` has a route of its own**
  (`k8s/roles/karakeep/builder.py:assets_route`). It keeps the rate limit and Authelia, and it
  sends stored files a Content-Security-Policy with no script. That policy leaves out `sandbox`,
  which upstream issues tie to blank PDF and video views. ENFORCED by the
  `karakeep-stored-files-get-a-policy-with-no-script` row of
  `tests/k8s/rendered_properties/_edge_property_rows.py`.

## No screenshots; the nightly pruner deletes while `karakeep_k8s_pruner_apply` is true

- **Karakeep takes no screenshots** (`CRAWLER_STORE_SCREENSHOT=false` in
  `k8s/roles/karakeep/builder.py:deployment`). The operator ruled that screenshots cost more backup storage than they are worth. No mount could keep
  them alone out of the weekly backup. The `karakeep-trusts-only-cloudflare-and-stores-no-screenshots` row of
  `tests/k8s/rendered_properties/_image_property_rows.py` is the guard. The archive pruner
  detaches the screenshots stored earlier, 30 days after each bookmark is archived.
- **`karakeep-archive-pruner`** (CronJob) prunes archived bookmarks by age. Setting
  `karakeep_k8s_pruner_apply` to false makes it log a dry run instead. Rules: `files/karakeep_archive_pruner.py`.

## The pruner's gate Job runs once per revision; a failed run holds it

- **The pruner's gate Job, in `karakeep-verify`.** `defaults/main.yml` names the CronJob in
  `flux_cronjob_gates`, so the renderer copies it into the Job
  `karakeep-archive-pruner-deploy-gate-<spec digest8>`, which Flux runs once per role revision
  after `karakeep` reads Ready. With
  `karakeep_k8s_pruner_apply` true the run deletes, so the gate is a mutation and names its
  rerun-safe test,
  `k8s/roles/karakeep/tests/test_archive_pruner.py::test_a_second_run_changes_nothing`.
  It keeps the CronJob's `app: karakeep-archive-pruner` label, which karakeep's `netpol_from`
  already admits. Two properties follow from the copy:
  - **A failed run holds the revision.** Any non-zero exit fails `karakeep-verify`,
    including the pruner's deliberate abort on a bookmark that comes back without its tags.
  - **`Forbid` does not keep the 05:15 firing off a gate run.** The copy carries no
    ownerReference to the CronJob. The rules key on age, so an overlapping run acts only on
    what is already due.

## A failed or missing nightly pruner run pages

The gate Job proves one run per revision, so two rules in the observability role's
`k8s/roles/observability/files/rules/pods.yaml` watch the nightly runs.

- **`KarakeepArchivePrunerFailed`** fires an hour after a scheduled run that has not
  succeeded. The Job runs a failed prune once more, which recomputes the list, so one refused API
  call pages nobody. The hold outlasts `karakeep_k8s_pruner_deadline_seconds`, so a run in progress
  stays quiet.
- **`KarakeepArchivePrunerNotReporting`** fires when the CronJob has not succeeded in three
  schedule periods. It covers a CronJob that is suspended, gone or no longer scheduling.

`tests/services/alert_rules/test_pods_rule_literals.py::test_the_rules_name_what_the_roles_and_the_script_render`
holds both rules to the CronJob's rendered name, schedule and deadline.

## AI tagging calls Claude through the OpenAI-compatible endpoint, and repeated failures page

- **The app has no Claude client.** Its OpenAI client reaches Claude at `OPENAI_BASE_URL`
  (`k8s/roles/karakeep/builder.py:deployment`), so the Secret's `OPENAI_API_KEY` holds a Claude
  key. `docs/deploy/secret-rotation.md` says how to scope that key.
- **To turn tagging off, set `INFERENCE_ENABLE_AUTO_TAGGING` to `false`.** The app ignores an
  env name it does not know, so check a name against upstream's `packages/shared/config.ts`.
- **`KarakeepTaggingFailing`** (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`) fires
  when several bookmarks fail tagging in 24 hours, whatever the cause.
- **To re-tag the bookmarks that failed, the operator uses Admin Settings, Background Jobs.**
  Only the operator holds an admin login.

## The reading-time tagger runs hourly, and repeated failures page

- **The `time-tagger` loop sleeps an hour after a successful run and 2 minutes after a failed
  one** (`k8s/roles/karakeep/builder.py:time_tagger_deployment`). A new bookmark gets its
  reading-time tag within the hour.
- **A run that cannot fetch exits non-zero, and the loop prints a `fatal:` line.**
  `WorkloadLogErrors` (`k8s/roles/loki-homelab/files/rules/homelab-logs.yaml`) counts that word,
  so it names `time-tagger` after about 45 minutes of failed runs, such as with a dead
  `KARAKEEP_PYTHON_API_KEY`.
  `k8s/roles/karakeep/tests/test_time_tagger_failures.py::test_a_failed_run_retries_soon_without_a_restart_and_trips_the_log_alert`
  holds the retry to that rule's threshold.
- **The liveness probe restarts a hung run only.** The loop stamps `/tmp/healthy` after a
  failed run too, so a failing fetch neither restarts the container nor fails the deploy check.

## Edit the tagger script and its sha256 row together; `AUTH_TRUSTED_ORIGINS` is two names

- **`files/karakeep-time-tagger.py` is a fork of upstream's script, held to its own sha256.**
  Edit the script and the `karakeep-time-tagger-script-matches-its-pinned-sha256` row of
  `tests/repo/_config_rows.py` together. `defaults/main.yml` names the upstream commit.
- **`AUTH_TRUSTED_ORIGINS` lists the two names the role routes, never upstream's `*`**.
  A browser that reaches the app by any other name is refused, so add that origin
  to the list in `k8s/roles/karakeep/builder.py:deployment` if one is ever needed. The
  `karakeep-auth-trusted-origins-are-its-own-names` row in
  `tests/k8s/rendered_properties/_image_property_rows.py` is the guard.

## A key rotation rolls meilisearch and the tagger; chrome is exempt

- `MEILI_MASTER_KEY` and `KARAKEEP_PYTHON_API_KEY` are env vars read once at container start.
  The renderer stamps its restart checksum on `karakeep-meilisearch` and
  `karakeep-time-tagger`, so a rotated key rolls both.
- `karakeep-chrome` reads no ConfigMap or Secret, so no karakeep config edit restarts chrome
  mid-crawl. A Secret or ConfigMap added to its pod needs a `NO_RESTART` entry in the builder.

## Meilisearch recovers by a reindex that only the operator can start

- **`karakeep-meili` has no backup and no snapshot; the index rebuilds from `karakeep-data`.**
  The operator ruled that a failed meilisearch migration, or a lost index volume, recovers by
  a reindex, not a restore.
- **The reindex is an admin action in the app.** Sign in as a karakeep admin, open Admin
  Settings, then Background Jobs, and run *Reindex All Bookmarks*. Only the operator holds an
  admin login. No session has one, and no Job or CronJob starts the reindex, so a session that
  finds search empty after a meilisearch bump reports it and stops.
- Search returns results again once the job's queue drains. The queue is the search-indexing
  count on the same page.

## Revert covers `karakeep-data` only; chromium write paths and `/run` need emptyDirs

- **chrome opens public pages only.** The `karakeep-chrome-egress` policy leaves out every
  private range, so a bookmark of a LAN page has no snapshot
  (`tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
- **The app reaches the internet, DNS, `karakeep-chrome` and `karakeep-meilisearch`, and no other
  private address**, through the `karakeep-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  The app itself also refuses a private address for a page, a feed or a webhook. A LAN target
  therefore needs both `CRAWLER_ALLOWED_INTERNAL_HOSTNAMES` and a rule in the policy
  (`scripts/renderer/builders/edge.py:egress`).
- Reverting `karakeep-data` alone desyncs the search index until a manual reindex.
- **Every path headless chromium writes needs its own emptyDir**, because `karakeep-chrome`
  runs on a read-only root. Add a path to `WRITABLE_PATHS` in
  `tests/k8s/rendered_properties/_read_only_path_property_rows.py` when a chromium flag makes it
  write somewhere new.
- **The app, meilisearch and the time-tagger run on a read-only root too**, each with a
  disk emptyDir at `/tmp`. A path one of them starts writing goes into
  the same `WRITABLE_PATHS` in `tests/k8s/rendered_properties/_read_only_path_property_rows.py`.
  The tagger's packages are installed into its image at build time, from
  `karakeep_k8s_tagger_packages` in `k8s/roles/karakeep/defaults/main.yml`.
- **The app's `/run` stays a Memory emptyDir**, or s6-overlay's preinit exits 111
  before the app starts. The `read-only-write-paths-are-emptydirs` row that reads
  `WRITABLE_PATHS` is the guard.

`k8s/roles/karakeep/docs/karakeep-image-and-prepull-record.md` holds the prepull Kustomization, the
backend NetworkPolicies, the in-cluster tagger image, what persists, and the reasons behind
each rule above.
