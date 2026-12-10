# prowlarr — indexer manager for the *arr stack

Prowlarr, with a `flaresolverr` Deployment beside it
(`k8s/roles/prowlarr/templates/deployment-flaresolverr.yaml.j2`) that solves Cloudflare
challenges for the indexers by rendering attacker-supplied pages in a headless browser.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=prowlarr` gates the rollout
- **Images:** `lscr.io/linuxserver/prowlarr` (`prowlarr_k8s_image`), `python`
  (`prowlarr_k8s_app_keys_image`), `ghcr.io/flaresolverr/flaresolverr`
  (`prowlarr_k8s_flaresolverr_image`), `ghcr.io/onedr0p/exportarr`
  (`prowlarr_k8s_exportarr_image`)
- **Route:** `prowlarr.local.<domain>` (LAN only), Authelia one_factor
- **Claim:** `prowlarr-config` (weekly -> B2 (default target))
<!-- /generated_from -->

## Editing: the route is LAN-only by the operator's ruling, and WireGuard covers remote use

- Manifest: `k8s/roles/prowlarr/templates/deployment.yaml.j2`,
  `k8s/roles/prowlarr/templates/deployment-flaresolverr.yaml.j2`
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  and the shared `k8s/templates/ingressroute-default.yaml.j2` renders no public name from it
  whatever `k8s_public_route` says. The operator ruled it: WireGuard
  covers remote use.

## Traps: stale API-key copies, a revert's indexer IDs, Prowlarr's own 429s, flaresolverr's fence and its burst-sized memory

- **Prowlarr keeps its own copy of each app's API key.** A stale copy fails every indexer
  push with a 401 while RSS through Prowlarr keeps working. The `prowlarr-app-keys` CronJob
  (`templates/app-keys-cronjob.yaml.j2`, `files/seed_prowlarr_app_keys.py`) writes the SOPS
  key back hourly and once per revision as a gate Job. A second run writes nothing
  (`k8s/roles/prowlarr/tests/test_seed_prowlarr_app_keys.py::test_a_second_run_writes_nothing`).
- **When `ProwlarrAppSyncFailing` pages, read the last `prowlarr-app-keys` run's log.** A
  failure other than the key needs a hand fix in Settings → Apps.
- **Prowlarr answers 400 to a Host header outside its Allowed Hosts list.**
  `k8s/templates/arr-allowed-hosts.yml.j2` derives the list from the Service names and the
  `.local.` route. A caller that uses an IP or another name fails quietly, because Prowlarr
  logs the rejection only at debug level.
- **A `prowlarr-config` revert desyncs indexer IDs.** The other *arr apps store the IDs
  Prowlarr assigned, so a rollback needs a manual re-sync. The next hourly run repairs any
  stale key the snapshot restored.
- **flaresolverr admits ingress from prowlarr alone**
  (`templates/networkpolicy-flaresolverr.yaml.j2`). A pod that must reach prowlarr but not
  flaresolverr, such as `prowlarr-verify`, never joins the fence's allow list.
- **A 429 from `prowlarr:9696/<id>/api` is Prowlarr's own failure backoff, not the site's.**
  Read Prowlarr's log for the failure that started it, such as a `Cloudflare protection
  detected` line. Tokyo Toshokan's search page needs the FlareSolverr proxy's tag on the
  indexer, which is UI state (#11514). A Query Limit adds 429s rather than removing them.
- **Move each Deployment's `progressDeadlineSeconds` with the wait.** Both read
  `k8s/roles/prowlarr/defaults/main.yml:manifests_rollout_timeout`, 780s for a cold pull.
- **Size flaresolverr's memory from a burst, not from steady state.** A full deploy hands a
  cold pod prowlarr's whole indexer re-sync at once. Keep
  `k8s/roles/prowlarr/defaults/main.yml:prowlarr_k8s_fs_mem_limit` at the measured burst,
  and record any refutation of `prowlarr_k8s_fs_disable_media` beside the flag.
- **Log churn drives PVC growth.** Keep `prowlarr_k8s_log_level` and `_log_rotate` in line
  with `k8s/roles/sonarr/defaults/main.yml`.

`docs/services/media/prowlarr-deploy-and-sizing.md` holds how each trap works, the deploy
path and the measurements behind the sizes.

## Autonomous-role contract

The `prowlarr-app-keys` CronJob writes Prowlarr's database with no human in the loop.

- **Scope.** It PUTs the `apiKey` field of the one Sonarr, Radarr and Lidarr application
  entry, and only when Prowlarr's own test of that entry fails on `ApiKey`. It never creates or
  deletes an entry.
- **Mode and arming.** Always armed. To stop it, remove the CronJob and its gate entry in
  `defaults/main.yml`; the per-revision gate goes with it.
- **Abort valves.** Any test failure other than the key, and an app with no entry or two, fail
  the run before any write. `activeDeadlineSeconds` bounds a hung run.
- **Required evidence.** Each run logs one count line, `prowlarr applications: N keys written`,
  in Loki; `ProwlarrAppSyncFailing` pages when the keys stay wrong.
- **Next-run review.** A run that writes a key outside a revert or a rotation means something
  else rewrites Prowlarr's entries; find it before widening the scope.
