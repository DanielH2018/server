# karakeep — bookmark archiving, with a search index and an AI tagger

Karakeep (the app), a `karakeep-chrome` headless-shell Deployment for page snapshots
(`k8s/roles/karakeep/templates/deployment-chrome.yaml.j2`), a
Meilisearch Deployment for search (`k8s/roles/karakeep/templates/deployment-meilisearch.yaml.j2`),
and a `time-tagger` Deployment that calls the app's API on a
loop to auto-tag bookmarks
(`k8s/roles/karakeep/templates/deployment-time-tagger.yaml.j2:DECIDED: a plain (non-subPath) ConfigMap mount under a re-exec loop`).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=karakeep` gates the rollout
- **Images:** `ghcr.io/karakeep-app/karakeep` (`karakeep_k8s_image`),
  `ghcr.io/karakeep-app/karakeep-chrome` (`karakeep_k8s_chrome_image`), `getmeili/meilisearch`
  (`karakeep_k8s_meili_image`), `ghcr.io/danielh2018/karakeep` (`karakeep_k8s_tagger_image`)
- **Route:** `karakeep.<domain>` · `karakeep.local.<domain>`, Authelia one_factor
- **Claims:** `karakeep-meili` (no backup (StorageClass longhorn-nobackup)), `karakeep-data`
  (weekly -> B2 (default target))
<!-- /generated_from -->

- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand. A merged change
  reaches the cluster when `promote` publishes and verifies the next bundle. `k8s_autodeploy: false`
  still stops Renovate's
  automerge of a pin bump.

## The Authelia bypass: public API paths only, `/api/auth/*` stays behind it

- **The Authelia bypass:** `/api/v1/`, `/api/trpc/`, `/api/assets` and `/api/health`, deliberately public
  (Bearer-token auth; the browser extension and mobile app can't pass 2FA, and they speak tRPC,
  not the REST API). `/api/health` takes no token: it returns a constant body, and the mobile
  app reads it for its connection test and its online indicator. `/api/version` stays behind
  Authelia, so the app's settings page cannot show the server version. `/api/auth/*` (next-auth's password login) stays behind Authelia on both
  names, because a bypass of all of `/api/` would put the app password alone in front of it on
  the internet (#1929). The `.local` monitoring route (homepage's widget, ClientIP-gated to the
  bridge IP and the pod CIDR) bypasses only `/api/v1/users/me/stats`, the one path the widget
  reads (#2018). Reading the block above, "Authelia" means the UI; the bypass list is what a
  client without a browser can reach.

## Edit the tagger script and its sha256 row together; `AUTH_TRUSTED_ORIGINS` is two names

- `files/karakeep-time-tagger.py` is a fork of upstream's script (not fetched at render time)
  because CI renders every template on a machine that has never deployed. It carries the
  logging changes of #8985 and lists `0-5m` in `TIME_TAGS`, the slot its estimate returns
  that upstream's list left out (#9095), so the `karakeep-time-tagger-script-matches-its-pinned-sha256` row
  of `tests/repo/_config_rows.py` holds it to its own sha256, and `defaults/main.yml` names the
  upstream commit it forked from. Edit the script and the row's hash together.
- **`AUTH_TRUSTED_ORIGINS` lists the two names the role routes, not upstream's `*`** (#5781).
  Since 0.34 the app signs in through better-auth, which accepts a sign-in only from
  `NEXTAUTH_URL` and the origins in this variable. Upstream defaults it to `*`, meaning
  whatever address the request arrived on. `deployment.yaml.j2` sets it to
  `https://<hostname>.<domain>,https://<hostname>.local.<domain>`, built from the same
  variables as `NEXTAUTH_URL`. A browser that reaches the app by a LAN IP or any other name
  is refused, so add that origin to the list if one is ever needed. The row
  `karakeep-auth-trusted-origins-are-its-own-names` in `tests/k8s/rendered_properties/_image_property_rows.py`
  fails on a `*`, on a missing variable and on an origin outside the `NEXTAUTH_URL` domain.

## `manifests_extra_rollouts` rolls meilisearch and the tagger; chrome is exempt

- `manifests_extra_rollouts` rolls `karakeep-meilisearch` and `karakeep-time-tagger` on every
  manifest change, not just a Secret change — `MEILI_MASTER_KEY` and
  `KARAKEEP_PYTHON_API_KEY` are env vars, injected once at container start, so a key rotation
  that doesn't also roll these two Deployments leaves them on the old value while `karakeep`
  itself gets the new one. Under Flux the renderer reads the same list and stamps its restart
  checksum annotation on `karakeep`, `karakeep-meilisearch` and `karakeep-time-tagger`, so a
  change to the role's render rolls all three.
- `karakeep-chrome` is listed too, with `restart_on: []` (#4564). The drain waits on the roll
  a `karakeep_k8s_chrome_image` bump makes, and no karakeep edit restarts chrome mid-crawl.
  The renderer honours the empty list, so chrome gets no restart checksum.
  The `extra-rollouts-restart-as-declared` row of `tests/repo/census_rows/test_census_rows_roles.py` pins
  both.

## No screenshots; the pruner only logs until `karakeep_k8s_pruner_apply` is true

- **Karakeep takes no screenshots** (`CRAWLER_STORE_SCREENSHOT=false` in
  `templates/deployment.yaml.j2`). The operator ruled on 2026-12-03, with B2 storage at 75% of
  its cap, that screenshots cost more backup storage than they are worth. They sit among the
  other assets under `assets/<user>/<asset-id>/`, so no mount could keep only them out of the
  weekly backup. A card without one shows the page's own preview image. The
  `karakeep-stores-no-screenshots` row of
  `tests/k8s/rendered_properties/_image_property_rows.py` is the guard. The archive pruner
  detaches the screenshots stored before the change, 30 days after each bookmark is archived.
- **`karakeep-archive-pruner`** (CronJob) prunes archived bookmarks by age, and only logs a
  dry run while `karakeep_k8s_pruner_apply` is false. Rules: `files/karakeep_archive_pruner.py`.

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

## Revert covers `karakeep-data` only; chromium write paths and `/run` need emptyDirs

- The snapshot/revert pair (`k8s/volume-snapshot` and `scripts/backup/volume_revert.py`) covers `karakeep-data`
  only — reverting it alone desyncs the search index until a manual reindex.
- `karakeep-chrome` runs on a read-only root, so every path headless chromium writes needs its
  own emptyDir: `/tmp` (profile, crash dumps, the shm files `--disable-dev-shm-usage` moves out
  of `/dev/shm`) and `/var/cache/fontconfig`. The fontconfig one fails quietly — chromium still
  starts, logs `Fontconfig error: No writable cache directories`, and rescans the font tree on
  every process start. The `karakeep-chrome-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_workload_property_rows.py` is the guard; add a path to its
  `CHROME_WRITABLE_PATHS` when a chromium flag makes it write somewhere new.
- **The app's `/run` is a Memory emptyDir** (#6387). Since 0.34.0 the image ships `/run`
  owned by `node` (karakeep-app/karakeep#3114). s6-overlay's preinit chowns `/run` to the
  container uid when the two differ, and the container runs as root with every capability
  dropped, so the chown fails and the container exits 111 before the app starts. A
  root-owned emptyDir leaves preinit nothing to change. The guard is the
  `karakeep-run-is-an-emptydir` row of `tests/k8s/rendered_properties/_image_property_rows.py`.

## Prepull, backend NetworkPolicies and the in-cluster tagger image

- **The images are pulled before the old pod stops** (#5778). `karakeep` and
  `karakeep-meilisearch` are `Recreate`, so a slow or failed pull of the 511 MB app image leaves
  karakeep down. `flux_prepull_timeout: 4500s` adds the
  `karakeep-prepull` Kustomization, whose one Job runs every image the four Deployments pull:
  the app, `karakeep-chrome`, meilisearch and the tagger. The Job copies the pods' *preferred*
  affinity for daniel-server, so a pod the scheduler sends elsewhere still pays a cold pull
  inside the 1200s rollout budget. `docs/services/karakeep-image-and-prepull-record.md` has the
  incident, and `defaults/main.yml` has the measurements.
  The `prepull-*` rows of `tests/k8s/rendered_properties/test_rendered_properties.py` hold the render.
- **The two backend NetworkPolicies ship in THIS role, not in netpol-baseline** (#1620).
  `deployment.yaml.j2`'s `wait-for-deps` initContainer retries `karakeep-chrome:9222` and
  `karakeep-meilisearch:7700` in an unbounded loop, and the baseline admits neither path, so a
  policy one role away meant `--tags karakeep` could stage a pod that sat in Init forever with
  no restart count to read. karakeep itself only DEGRADES without meilisearch — it logs search
  errors and serves — so the warrant is the init gate rather than the app, which is the one
  difference from authelia's session store (#1609, where the app exits).
  `tests/services/apps/test_karakeep_backend_policies.py` pins the co-location, the ports and
  the two files' place in the role's resolved `manifests_files`. Each port and caller list is a `netpol_fences` item with
  `role_owned: true` on this role's containers_list entry, and each template renders its item
  through the `networkpolicy` macro. The policies carry no `netpol_baseline_enforced` branch: that
  lever is a netpol-baseline role default and role defaults are role-scoped, so it does not
  resolve here.
- **The time-tagger's image is built in-cluster**, from `templates/Dockerfile.j2`, since #2672
  — one `chown` layer over the pinned `ghcr.io/astral-sh/uv` digest, plus
  `UV_CACHE_DIR=/uv-cache`. It exists only so the tagger can run as uid 1000. Two paths blocked
  that from the manifest side, and neither was reachable with a securityContext: `uv pip
  install --system` writes the image's own site-packages on every container start, and the uv
  cache was mounted at `/root/.cache/uv`, behind Debian's 0700 `/root`. The relocation is why
  the mount path and `UV_CACHE_DIR` have to move together. The base digest sits in that `FROM`
  line, where Renovate's dockerfile manager reads it. A
  merged bump moves the content tag, and promote's `images` job builds
  `ghcr.io/danielh2018/karakeep` and rolls the pods that run it. `renovate.json`'s
  denylist-marker rule lists the file because this role is `k8s_autodeploy: false`. The
  defaults name `<k8s_registry_pull_host>`; the renderer rewrites the ref to GHCR with
  `imagePullPolicy: IfNotPresent`, and the glance prints the GHCR repository. A cold pull stays
  inside the 1200s budget (`docs/services/karakeep-image-and-prepull-record.md` has the
  measurement), and `karakeep-prepull` pulls it before `karakeep` applies, so the `Recreate` pod
  is not down for that pull.
  The image is named `karakeep`, not `karakeep-time-tagger`. The pod the rebuild has to roll is the tagger's,
  which `manifests_extra_rollouts` already covers. The main pod's `wait-for-deps` initContainer
  runs this image too — it is the role's only image with a `python3` and no s6 init — so both
  init containers assert uid 1000 as well.

## What persists, the four Kustomizations and the SOPS keys

- **Four Kustomizations.** `karakeep-snapshot` snapshots `karakeep-data` before `karakeep`
  applies, so the stateful hold covers every revision that moves it.
  `karakeep-prepull` pulls all four Deployments' images onto their node beside it, and
  `karakeep` depends on both (#5778). `karakeep` waits up to its 1200s
  `manifests_rollout_timeout`. `karakeep-verify` then runs the archive
  pruner's gate (above).
- **Persists:** `karakeep-data` (`longhorn`, backed up, ~487M) — bookmark library, page
  snapshots, `db.db`. `karakeep-meili` (`longhorn-nobackup`, ~286M) — the search index,
  deliberately unseeded and unbacked-up: it's rebuildable from `db.db` by reindexing.
- **Secrets (SOPS keys, not values):** `karakeep_meili_master_key`, `karakeep_gemini_api_key`
  (as `OPENAI_API_KEY`), `karakeep_python_api_key` (the tagger's).
