# prowlarr — indexer manager for the *arr stack

Prowlarr, with a `flaresolverr` Deployment beside it
(`k8s/roles/prowlarr/builder.py:flaresolverr`) that solves Cloudflare
challenges for the indexers by rendering attacker-supplied pages in a headless browser.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=prowlarr` gates the rollout
- **Images:** `lscr.io/linuxserver/prowlarr` (`prowlarr_k8s_image`),
  `ghcr.io/flaresolverr/flaresolverr` (`prowlarr_k8s_flaresolverr_image`), `python`
  (`k8s_python_image`), `alpine` (`k8s_alpine_image`), `ghcr.io/onedr0p/exportarr`
  (`k8s_exportarr_image`)
- **Route:** `prowlarr.local.<domain>` (LAN only), Authelia one_factor
- **Claim:** `prowlarr-config` (weekly -> B2 (default target))
<!-- /generated_from -->

## Editing: the route is LAN-only by the operator's ruling, and WireGuard covers remote use

- Manifests: `k8s/roles/prowlarr/builder.py`, which writes prowlarr's
  Deployment beside flaresolverr's and takes the exportarr sidecar and the
  login and Allowed Hosts env from `scripts/renderer/builders/servarr.py`.
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  and `scripts/renderer/builders/edge.py:default_ingressroutes` renders no public name from it
  whatever `k8s_public_route` says. The operator ruled it: WireGuard
  covers remote use.

## Both root filesystems are read-only; prowlarr's abc runs as uid 911

- **prowlarr runs with `readOnlyRootFilesystem: true` and `S6_READ_ONLY_ROOT=1`.** The LSIO
  init detects the read-only root and skips its writes outside `/config` and `/run`. `/run` is
  a 64Mi Memory emptyDir, and `/tmp` is a disk emptyDir. Any other path a new image version
  writes needs its own emptyDir.
- **`TMPDIR` names `/tmp`, not the image's `/run/prowlarr-temp`.** Prowlarr's scheduled backup
  copies the whole `prowlarr.db` into its temp folder before zipping it. On the 64Mi `/run`,
  the first backup after the database outgrew it would evict the pod.
- **abc keeps the image's uid 911, and `/config` is owned by 911.** On a read-only root the
  init skips the `usermod` that applies `PUID` and `PGID`, then re-owns `/config` to abc.
  Nothing else mounts `prowlarr-config`: exportarr and the `prowlarr-app-keys` seed reach
  Prowlarr over its API. A writable root would chown `/config` back to the estate uid on its
  next start.
- **flaresolverr's `/app` is an emptyDir seeded from its image.** undetected_chromedriver
  patches `/app/chromedriver` in place, and the image's `HOME` is `/app`, where Chrome keeps
  its cache. The `seed-app` init container
  (`scripts/renderer/builders/workload.py:seed_from_image_init`) copies the tree as uid 1000,
  flaresolverr's own uid. `/tmp` holds the Chrome profile and Xvfb's socket. A missed write
  path fails the startup browser test, so the pod never goes Ready and the old pod keeps
  serving.

## Traps: stale API-key copies, a revert's indexer IDs, Prowlarr's own 429s, flaresolverr's fence and its burst-sized memory

- **Prowlarr keeps its own copy of each app's API key.** A stale copy fails every indexer
  push with a 401 while RSS through Prowlarr keeps working. The `prowlarr-app-keys` CronJob
  (`k8s/roles/prowlarr/builder.py:app_keys`, `files/seed_prowlarr_app_keys.py`) writes the SOPS
  key back hourly and once per revision as a gate Job. A second run writes nothing
  (`k8s/roles/prowlarr/tests/test_seed_prowlarr_app_keys.py::test_a_second_run_writes_nothing`).
- **When `ProwlarrAppSyncFailing` pages, read the last `prowlarr-app-keys` run's log.** A
  failure other than the key needs a hand fix in Settings → Apps.
- **Prowlarr shows no login form to a LAN client, so Authelia is the login there.**
  `scripts/renderer/builders/servarr.py:login_env` has the settings and the reason.
- **Prowlarr answers 400 to a Host header outside its Allowed Hosts list.**
  `scripts/renderer/builders/servarr.py:allowed_hosts_env` derives the list from the Service names and the
  `.local.` route. A caller that uses an IP or another name fails quietly, because Prowlarr
  logs the rejection only at debug level.
- **A `prowlarr-config` revert desyncs indexer IDs.** The other *arr apps store the IDs
  Prowlarr assigned, so a rollback needs a manual re-sync. The next hourly run repairs any
  stale key the snapshot restored.
- **flaresolverr admits ingress from prowlarr alone**
  (`k8s/roles/prowlarr/builder.py:flaresolverr_fence`). A pod that must reach prowlarr but not
  flaresolverr, such as the key repair's `prowlarr-verify`, never joins the fence's allow list.
- **Prowlarr reaches Sonarr, Radarr, Lidarr, flaresolverr, DNS and the internet, and no other
  private address**, through the `prowlarr-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_the_named_pods_are_dns_and_the_apps_it_dials`).
  An application, download client or notification on another private address needs a rule in
  `k8s/roles/prowlarr/builder.py:manifests`. A `.local.` name fails, because Traefik is not on
  the list.
- **flaresolverr reaches the internet and DNS, and no private address**, through the
  `flaresolverr-egress` policy
  (`tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`).
- **A 429 from `prowlarr:9696/<id>/api` is Prowlarr's own failure backoff, not the site's.**
  Read Prowlarr's log for the failure that started it, such as a `Cloudflare protection
  detected` line. An indexer reaches FlareSolverr only when it carries that proxy's tag, which
  is UI state. A Query Limit adds 429s rather than removing them.
- **A flaresolverr `Timeout after 60.0 seconds` line names no indexer.** Prowlarr's
  `Request for <indexer> failed with exception ... flaresolverr:8191` line in the same second
  names it. On 2026-12-10 and 12-11 every such timeout was 1337x's.
- **Move each Deployment's `progressDeadlineSeconds` with the wait.** Both read
  `k8s/roles/prowlarr/builder.py:ROLLOUT_TIMEOUT`, 780s for a cold pull.
- **Size flaresolverr's memory from a burst, not from steady state.** A full deploy hands a
  cold pod prowlarr's whole indexer re-sync at once. Keep
  `k8s/roles/prowlarr/defaults/main.yml:prowlarr_k8s_fs_mem_limit` at the measured burst,
  and record any refutation of `prowlarr_k8s_fs_disable_media` beside the flag.
- **Log churn drives PVC growth.** The four *arr apps take their log level and file count from
  `scripts/renderer/builders/servarr.py:log_env`.

`k8s/roles/prowlarr/docs/prowlarr-deploy-and-sizing.md` holds how each trap works, the deploy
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
