# prowlarr record — the deploy path, the API-key repair and flaresolverr's sizing

Working-out moved off `k8s/roles/prowlarr/CLAUDE.md`, which a session reads on every touch of
the role. The role doc keeps the rules. This page keeps how the role deploys, how each trap
works and the measurements behind flaresolverr's sizes.

## How the role deploys: Flux applies it, a snapshot Job guards `prowlarr-config`, and `-lsNN` tags hide breaking bumps

- **The `-lsNN` linuxserver tag scheme** means a breaking bump can hide as a routine patch
  bump. `prowlarr_k8s_flaresolverr_image` is its own Deployment, and `k8s_exportarr_image` is a sidecar in the prowlarr pod.
- **Port:** 9696
- **Persists:** `prowlarr-config` PVC (`longhorn`, ~84Mi) — indexer definitions and their API
  keys. flaresolverr's browser profile is disposable and sits on an emptyDir.
- **Secrets:** `prowlarr_api_key` (also reused as the exportarr sidecar's credential —
  Prowlarr has no scoped read-only key to mint instead).
- **Flux applies it.** Its `containers_list`
  entry is in `k8s/services.yml`, so nothing applies it by hand, and a merged change reaches the cluster
  when `promote` publishes and verifies the next bundle. authelia and traefik are flux-owned too,
  so the Kustomization lists them in `dependsOn`, and Flux applies this tag only after their
  Kustomizations are Ready.
- **The `prowlarr-snapshot` Job snapshots `prowlarr-config` before each revision applies**
  (`k8s_autodeploy_snapshot_pvcs: [prowlarr-config]`). The prowlarr Kustomization depends on
  it, so a revision applies only after the snapshot is ready. The Deployment is `Recreate`. A
  failed revision writes the stateful hold, and nothing reverts the claim on its own: the
  operator follows the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
  `k8s_autodeploy: true` still lets Renovate automerge the image bump.
- **Its checks.** The Kustomization's `wait` holds both Deployments' rollout. The
  `prowlarr-verify` Kustomization runs the flaresolverr isolation probe, the seed Job that
  writes the Discord notification, and the app-keys seed's gate Job.

## How the API-key repair works

- **Prowlarr keeps its own copy of each app's API key.** Settings → Apps stores the Sonarr,
  Radarr and Lidarr keys in Prowlarr's database. A stale copy fails every indexer push with a
  401 while RSS through Prowlarr keeps working.
- **`k8s/roles/prowlarr/builder.py:app_keys` writes the SOPS keys into those entries.** The
  `prowlarr-app-keys` CronJob runs `files/seed_prowlarr_app_keys.py` hourly, reading each key
  from the app's `<app>-exportarr` Secret. Prowlarr's API masks `apiKey` as `********`, so the
  script cannot compare keys. It sends each entry unchanged to `POST /api/v1/applications/test`,
  which tests the app with the stored key, and PUTs the SOPS key only when that test fails on
  `ApiKey`. A PUT pushes every indexer to the app, so a second run writes nothing.
  Any other test failure, or an app with no entry or two, fails the run without a write.
- **The seed also runs once per revision, as a gate Job.** `flux_cronjob_gates` copies the
  `jobTemplate` into `prowlarr-verify` as `prowlarr-app-keys-deploy-gate-<spec digest8>`. The
  copy's role digest renames it on every prowlarr revision, and the `jobTemplate` embeds the
  ciphertext digest of the three keys, so a key rotation renames it too.
  `flux_verify_after` holds `prowlarr-verify` until sonarr, radarr and Lidarr are Ready.
- **The next hourly run repairs a `prowlarr-config` revert.** The revert changes no render, so
  the gate does not run after it. The scheduled run writes back any stale key the snapshot
  restored. Prowlarr raises `ApplicationLongTermStatusCheck` only after 6 hours of failed
  syncs, so the run lands before `ProwlarrAppSyncFailing` in
  `k8s/roles/observability/files/rules/arr-apps.yaml` reads it from the exportarr sidecar's
  `prowlarr_system_health_issues` series.
- **A revert desyncs indexer IDs.** Unlike sonarr/radarr/jellyfin, which self-heal a
  volume revert (rescan, re-download, existence check), Prowlarr pushes indexer config to the
  other *arr apps and they store Prowlarr-assigned IDs back.

## flaresolverr's fence and the verify Jobs

- **flaresolverr is fenced to ingress from prowlarr alone**, via
  `k8s/roles/prowlarr/builder.py:flaresolverr_fence` — a deliberate narrowing from the Compose-era
  isolated network, since egress policies on this cluster don't hold but ingress does.
- **`k8s/roles/prowlarr/builder.py:verify_job` proves flaresolverr's fence holds.** The renderer emits it
  into `prowlarr-verify`, which Flux applies once `prowlarr` is Ready. The Job runs
  `files/prowlarr_verify.py`: prowlarr's port must answer, as the control, and flaresolverr's
  must refuse. Its pod carries `app: prowlarr-verify`, which prowlarr's `netpol_from` lists
  and flaresolverr's fence must never admit. Its spec embeds a digest of flaresolverr's
  rendered NetworkPolicy and Deployment, so an edit to either makes Flux run it again.
  `verify_job`'s docstring carries the caller census, and `tests/test_prowlarr_verify.py` checks both
  fences against the pod.
- **Prowlarr's all-indexers-down error pages through `ArrHealthFailing`** in
  `k8s/roles/observability/files/rules/arr-apps.yaml` once it has lasted an hour.

## A 429 from Prowlarr's per-indexer API is Prowlarr's own failure backoff

- **Prowlarr answers 429 while an indexer sits in failure backoff.** The body reads
  `<error code="429" description="Indexer is disabled till <time> due to recent failures." />`.
  Lidarr logs it as `429.TooManyRequests (142 bytes)` and as `API Request Limit reached for
  <indexer> (Prowlarr)`, then skips that indexer for a minute. Prowlarr logs nothing when it
  sends the 429, and `indexerstatus` lists the indexer only until the backoff ends. Prowlarr
  never contacts the site during the backoff, so one upstream failure can produce 429s for
  hours with no new upstream line in Prowlarr's log.
- **The failure behind the backoff is in Prowlarr's log, not Lidarr's.** Search Prowlarr's
  log for `Cloudflare protection detected for [<indexer>]` and `Unable to connect to
  <indexer>`. Each 429 follows one of these lines.
- **`Tokyo Toshokan` is removed.** 63 of 211 searches to it failed and nothing was downloaded
  from it, so the operator deleted it from Prowlarr on 2026-12-26. Restoring an older
  `prowlarr-config` snapshot brings it back.
- **A search reaches flaresolverr only when the indexer carries the FlareSolverr proxy's
  tag.** Prowlarr routes a request through an indexer proxy by matching tags. Tags and
  proxies are UI state in `prowlarr.db`, and nothing in this repo writes them.
  To check an indexer, open it under Indexers in the UI and compare its tags with those of the
  `Flaresolverr` proxy (Settings -> Indexers).
- **1337x caused FlareSolverr's timeouts.** In the 24 hours ending 2026-12-11 13:25 UTC,
  FlareSolverr logged 9 `Error solving the challenge. Timeout after 60.0 seconds.` lines. Each
  one came within 7 seconds of a Prowlarr line naming 1337x, either `Request for 1337x failed
  with exception ... flaresolverr:8191` or `1337x server is currently unavailable ... Http
  request timed out` (#11881).
- **FlareSolverr's own error line names no indexer.** To attribute one, read Prowlarr's log
  for the same second: the `Cardigann: Request for <indexer> failed with exception` line
  names the indexer whose challenge failed. FlareSolverr logs only at `warning`, so a
  successful solve leaves no line.
- **flaresolverr was idle, not starved, during those timeouts.** At the 02:58 and 12:06 UTC
  timeouts on 2026-12-11, its peak CPU over the surrounding 10 minutes was 0.0002 cores
  against a 2-core limit, with no CFS throttling. Its working set peaked at 1.57 GiB against
  the 2048Mi limit. A larger CPU or memory limit therefore does not shorten these solves.
- **A Query Limit or a slower backlog search does not stop these 429s.** A Query Limit is a
  second source of 429s: Prowlarr answers `User configurable Indexer Query Limit of N ...
  reached` once it is spent. Spacing Lidarr's searches changes nothing either, because a site
  behind a Cloudflare challenge puts it before every search, whatever the pacing.

## The rollout wait and flaresolverr's memory

- **Both Deployments wait 780s, above the shared default.** A cold pull on daniel-server took 8m54s for the
  292 MB flaresolverr image and 3m41s for prowlarr's own (#2369). The budget is
  `k8s/roles/prowlarr/builder.py:ROLLOUT_TIMEOUT`, which Flux's `timeout` and each Deployment's
  `progressDeadlineSeconds` read. The deadline has to move with the wait, or the Deployment
  fails at the 600s default anyway.
- **flaresolverr's memory limit is sized from a burst, not from steady state.** It launches a
  fresh headless Chromium per solve, so a full deploy that restarts the *arr stack hands a cold
  pod prowlarr's whole indexer re-sync at once. That burst OOM-killed it at the old 1024Mi cap on
  2026-09-28 (#2883) and failed the deploy at the stabilisation gate.
  `prowlarr_k8s_fs_mem_limit` in the defaults file carries the measurements, and why
  `prowlarr_k8s_fs_mem_request` deliberately stays far below it. Upstream exposes no
  concurrency cap, so sizing is the only lever on how many browsers run at once.
- **`prowlarr_k8s_fs_disable_media` is the second lever — on how expensive each browser is.**
  It sets FlareSolverr's `DISABLE_MEDIA`, so the browser loads no images, CSS or other media
  while it solves a challenge (#2893). Upstream documents it as a bandwidth saving, not a
  memory one. The 7d measurement confirms that: the peak with the flag on was 1112Mi, above
  the 934Mi recorded without it (#2962). `prowlarr_k8s_fs_mem_limit` therefore stays at
  2048Mi, and the measurement sits beside the flag in the defaults file. The failure mode it
  risks lands on the indexers rather than on this pod: a challenge type needing an image or a
  stylesheet stops solving, and monitor-bridge's `prowlarr_indexers` check pages. Revert by
  setting `prowlarr_k8s_fs_disable_media` false and deploying, then record the refutation
  beside it.
- **Log churn, not log size, drives PVC growth.** `prowlarr_k8s_log_level`/`_log_rotate`
  override upstream's noisier defaults; see `k8s/roles/sonarr/defaults/main.yml` for the full
  rationale, shared across the *arr roles.
