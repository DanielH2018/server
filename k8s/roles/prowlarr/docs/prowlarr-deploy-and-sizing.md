# Prowlarr and FlareSolverr

Prowlarr manages the indexers that Sonarr, Radarr and Lidarr search. FlareSolverr runs beside it
in its own Deployment and solves Cloudflare challenges with a headless browser. This page covers
errors, deploys, the API-key repair and FlareSolverr's sizes. `k8s/roles/prowlarr/CLAUDE.md`
holds the rules for editing the role.

## A 429 from Prowlarr is its own failure backoff

Prowlarr answers 429 on its per-indexer API while an indexer sits in failure backoff. The body
reads `<error code="429" description="Indexer is disabled till <time> due to recent failures." />`.
Lidarr logs it as `429.TooManyRequests (142 bytes)` and `API Request Limit reached for <indexer>
(Prowlarr)`, then skips the indexer for a minute.

Prowlarr does not contact the site during the backoff and logs nothing when it sends the 429. So
one failure can produce 429s for hours with no new line in its log.

- **Find the failure in Prowlarr's log, not Lidarr's.** Search for `Cloudflare protection
  detected for [<indexer>]` or `Unable to connect to <indexer>`. Each 429 follows one of these.
- **A Query Limit or a slower backlog search does not help.** A spent Query Limit is a second
  source of 429s. A site behind a Cloudflare challenge puts it before every search, whatever the
  pacing.

## FlareSolverr timeouts

- **To find which indexer failed**, read Prowlarr's log for the same second as FlareSolverr's
  `Error solving the challenge. Timeout after 60.0 seconds.` The `Cardigann: Request for
  <indexer> failed with exception` line names it. FlareSolverr's own line names none, and it logs
  only at `warning`, so a successful solve leaves no line.
- **To check that an indexer uses FlareSolverr**, open it under Indexers and compare its tags with
  those of the `Flaresolverr` proxy (Settings -> Indexers). Prowlarr routes by matching tags. The
  tags are UI state in `prowlarr.db`, and nothing in this repo writes them.
- **A larger CPU or memory limit does not shorten a slow solve.** At the timeouts on 2026-12-11,
  peak CPU was 0.0002 cores of a 2-core limit, and memory peaked at 1.57 GiB of 2048Mi.

When every indexer is down for an hour, `ArrHealthFailing` pages.

## How the role deploys

Flux applies the role. A merged change reaches the cluster when `promote` publishes and verifies
the next bundle. The Kustomization depends on authelia's and traefik's.

- **The `prowlarr-snapshot` Job snapshots `prowlarr-config` before each revision applies.** The
  Deployment is `Recreate`. A failed revision writes the stateful hold, and nothing reverts the
  claim on its own. Follow the revert steps in
  `docs/recovery/drills/volume-snapshot-drills.md`.
- **Renovate automerges the image bump** (`k8s_autodeploy: true`). The linuxserver `-lsNN` tags
  can hide a breaking bump as a routine patch.
- **The `prowlarr-verify` Kustomization checks the result.** It proves FlareSolverr's
  NetworkPolicy and runs the API-key repair once.
- **Both Deployments wait 780s.** A cold pull on daniel-server took 8m54s for FlareSolverr's
  image and 3m41s for Prowlarr's. `k8s/roles/prowlarr/builder.py:ROLLOUT_TIMEOUT` sets Flux's
  `timeout` and each `progressDeadlineSeconds`. Move them together.

Prowlarr listens on port 9696. `prowlarr-config` holds the indexer definitions and their API keys.
FlareSolverr's browser profile is disposable and sits on an emptyDir. The exportarr sidecar uses
`prowlarr_api_key`, because Prowlarr has no read-only key.

## How the API-key repair works

Prowlarr keeps its own copy of each app's API key under Settings → Apps. A stale copy fails every
indexer push with a 401, while RSS through Prowlarr keeps working.

The `prowlarr-app-keys` CronJob (`k8s/roles/prowlarr/builder.py:app_keys`) runs
`files/seed_prowlarr_app_keys.py` hourly. It reads each key from the app's `<app>-exportarr`
Secret. Prowlarr's API masks `apiKey` as `********`, so the script cannot compare keys. Instead it
sends each entry unchanged to `POST /api/v1/applications/test`. It writes the SOPS key only when
that test fails on `ApiKey`. Any other test failure, or an app with no entry or two, fails the run
without a write.

- **It also runs once per revision.** `flux_cronjob_gates` copies it into `prowlarr-verify`, so a
  key rotation reruns it. `flux_verify_after` holds that until sonarr, radarr and Lidarr are
  Ready.
- **The next hourly run repairs a reverted `prowlarr-config`.** A revert changes no render, so
  only the schedule writes back the stale keys. `ProwlarrAppSyncFailing` pages after 6 hours of
  failed syncs.
- **A revert also desyncs indexer IDs.** The other apps store the IDs Prowlarr assigned, so
  re-sync the indexers by hand.

## FlareSolverr's NetworkPolicies

`k8s/roles/prowlarr/builder.py:flaresolverr_fence` admits only Prowlarr, because FlareSolverr
renders attacker-supplied pages.

`k8s/roles/prowlarr/builder.py:verify_job` runs `files/prowlarr_verify.py`. Prowlarr's port must
answer, as the control, and FlareSolverr's must refuse. Its pod carries `app: prowlarr-verify`,
which Prowlarr admits and FlareSolverr must never admit. An edit to that fence or to
FlareSolverr's Deployment makes Flux run it again.

The `flaresolverr-egress` policy admits the internet and DNS, and no private address. The Job
does not test it, so an edit to it alone does not run the Job.

## FlareSolverr's memory

FlareSolverr starts a fresh Chromium for each solve. A full deploy of the *arr stack hands a cold
pod Prowlarr's whole indexer re-sync at once, so size the memory limit from that burst. Upstream
has no concurrency cap.

- **The limit is `prowlarr_k8s_fs_mem_limit`, 2048Mi.** The request stays far lower.
- **`prowlarr_k8s_fs_disable_media` stops the browser loading images and CSS.** It saves
  bandwidth, not memory: the 7-day peak was 1112Mi with it on and 934Mi without. Its risk is that
  a challenge needing an image or stylesheet stops solving. The `prowlarr_indexers` check
  pages only after an indexer has failed for a week, and never for 1337x or The Pirate Bay. To
  revert, set it false, deploy, and record why beside the flag.
- **Log churn drives the claim's growth.** `scripts/renderer/builders/servarr.py:log_env` lowers
  upstream's defaults for all four *arr apps, and says why.

## Why it works this way

- **2026-09-28.** A burst of solves OOM-killed FlareSolverr at a 1024Mi limit and failed the
  deploy.
- **2026-12-11.** FlareSolverr's timeouts in the previous 24 hours, 9 of them, all came from
  1337x.
- **2026-12-26.** The operator removed `Tokyo Toshokan`: 63 of 211 searches failed and nothing
  was downloaded from it. Restoring an older `prowlarr-config` snapshot brings it back.
