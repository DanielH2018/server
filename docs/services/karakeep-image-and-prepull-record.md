# Karakeep image and pre-pull record

This page keeps the incidents, measurements and working-out behind the rules in `k8s/roles/karakeep/CLAUDE.md`, which a session reads on every touch of the role. The role doc keeps the rules. After the two pull records, this page holds the full reasons for each rule, the prepull Kustomization, the backend NetworkPolicies, the in-cluster time-tagger image and what persists.

## Why the images are pulled before the old pod stops

`karakeep` and `karakeep-meilisearch` are `Recreate` Deployments. On 2026-10-19 a digest bump of the 511 MB app image pulled from GHCR for 16.5 minutes and failed on a corrupt layer. Karakeep stayed down from the apply until the `settle` step of `promote` held the revision (#5778).

The `karakeep-prepull` Kustomization is the fix. Its one Job runs every image the four Deployments pull, and `flux_prepull_timeout: 4500s` bounds it. The Job copies the pods' preferred affinity for daniel-server, so a pod the scheduler sends elsewhere still pays a cold pull inside the 1200s rollout budget. `k8s/roles/karakeep/defaults/main.yml` has the measurements.

## The time-tagger image pull cost

The in-cluster time-tagger image is 91.3 MB in six layers. On 2026-10-18 its largest layer (28.2 MB) pulled from GHCR at 0.32-0.34 MB/s, so a cold pull takes about 270-290s. That is inside the 1200s rollout budget.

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
  whatever address the request arrived on. `k8s/roles/karakeep/builder.py` sets it to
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

## Revert covers `karakeep-data` only; chromium write paths and `/run` need `emptyDirs`

- The snapshot/revert pair (`k8s/volume-snapshot` and `scripts/backup/volume_revert.py`) covers `karakeep-data`
  only — reverting it alone desyncs the search index until a manual reindex.
- `karakeep-chrome` runs on a read-only root, so every path headless chromium writes needs its
  own emptyDir: `/tmp` (profile, crash dumps, the shm files `--disable-dev-shm-usage` moves out
  of `/dev/shm`) and `/var/cache/fontconfig`. The fontconfig one fails quietly — chromium still
  starts, logs `Fontconfig error: No writable cache directories`, and rescans the font tree on
  every process start. The `karakeep-chrome-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_workload_property_rows.py` is the guard; add a path to its
  `CHROME_WRITABLE_PATHS` when a chromium flag makes it write somewhere new.
- **The app and meilisearch run on a read-only root too.** s6-overlay 3.2.1.0 writes only
  under `/run`, and `S6_READ_ONLY_ROOT=1` changes nothing but preinit's check that `/run` is
  writable. The workers write their temp files under `os.tmpdir()`: video downloads, crawled
  assets, PDF and HTML parsing, backups and uploads. `yt-dlp`, `monolith`, `gs` and
  SQLite's temp store write to `/tmp` as well. Meilisearch keeps its database, dumps and
  snapshots under `WORKDIR /meili_data` and spills index builds to `/tmp`. Its
  `MEILI_UPGRADE_DB` migration writes the VERSION file into the database directory and
  reindexes through the same spill code, so a version bump writes nowhere new. Each `/tmp`
  is a disk emptyDir, not Memory, so temp files do not count against the memory limit. The
  `karakeep-read-only-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_read_only_path_property_rows.py` is the guard.
- The time-tagger runs on a read-only root too. Its packages are in the image, so it writes
  only `/tmp`: the bookmark cache `/tmp/bookmarks.temp` and the liveness stamp `/tmp/healthy`.
  The same row holds its `/tmp` emptyDir.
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
  The app Deployment's `wait-for-deps` initContainer retries `karakeep-chrome:9222` and
  `karakeep-meilisearch:7700` in an unbounded loop, and the baseline admits neither path, so a
  policy one role away meant `--tags karakeep` could stage a pod that sat in Init forever with
  no restart count to read. karakeep itself only DEGRADES without meilisearch — it logs search
  errors and serves — so the warrant is the init gate rather than the app, which is the one
  difference from authelia's session store (#1609, where the app exits).
  `tests/services/apps/test_karakeep_backend_policies.py` pins the co-location, the ports and
  the two files' place in the role's resolved `manifests_files`. Each port and caller list is a `netpol_fences` item with
  `role_owned: true` on this role's `containers_list` entry, and `k8s/roles/karakeep/builder.py` renders each item
  through `scripts/renderer/builders/edge.py`'s `networkpolicy`. The policies carry no `netpol_baseline_enforced` branch: that
  lever is a netpol-baseline role default and role defaults are role-scoped, so it does not
  resolve here.
- **The time-tagger's image is built in-cluster**, from `templates/Dockerfile.j2`, since #2672
  — one `uv pip install --system` layer over the pinned `ghcr.io/astral-sh/uv` digest. That
  layer installs the script's packages, `karakeep_k8s_tagger_packages` in
  `defaults/main.yml`, at build time. Nothing then writes the container's root filesystem, so
  the tagger runs as uid 1000 with `readOnlyRootFilesystem: true` and writes only its `/tmp`
  emptyDir. A pin bump changes the rendered Dockerfile, which moves the content tag and
  rebuilds the image. The base digest sits in that `FROM`
  line, where Renovate's dockerfile manager reads it. A
  merged bump moves the content tag, and promote's `images` job builds
  `ghcr.io/danielh2018/karakeep` and rolls the pods that run it. `renovate.json`'s
  denylist-marker rule lists the file because this role is `k8s_autodeploy: false`. The
  defaults name it through `k8s_ghcr_pull_host`, with `imagePullPolicy: IfNotPresent`, and
  the glance prints the GHCR repository. A cold pull stays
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
  pruner's gate (`k8s/roles/karakeep/CLAUDE.md`, *The pruner's gate Job runs once per revision*).
- **Persists:** `karakeep-data` (`longhorn`, backed up, ~487M) — bookmark library, page
  snapshots, `db.db`. `karakeep-meili` (`longhorn-nobackup`, ~286M) — the search index,
  deliberately unseeded and unbacked-up: it's rebuildable from `db.db` by reindexing.
- **Secrets (SOPS keys, not values):** `karakeep_meili_master_key`, `karakeep_gemini_api_key`
  (as `OPENAI_API_KEY`), `karakeep_python_api_key` (the tagger's).
