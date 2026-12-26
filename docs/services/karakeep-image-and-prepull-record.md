# Karakeep Image

Karakeep is the bookmark archive. It runs as four Deployments: the app, `karakeep-chrome`,
`karakeep-meilisearch` for search and `karakeep-time-tagger`. This page says how their images reach
the node, what the fences and read-only roots allow, and what persists.
`k8s/roles/karakeep/CLAUDE.md` holds the rules for editing the role.

## The images are pulled before the old pod stops

`karakeep` and `karakeep-meilisearch` are `Recreate` Deployments, so a slow or failed pull of the
511 MB app image would leave Karakeep down. `flux_prepull_timeout: 4500s` adds the
`karakeep-prepull` Kustomization. Its one Job runs every image the four Deployments pull.

The Job copies the pods' preferred affinity for daniel-server. A pod the scheduler sends elsewhere
still pays a cold pull inside the 1200s rollout budget. `k8s/roles/karakeep/defaults/main.yml` has
the measurements. The `prepull-*` rows of
`tests/k8s/rendered_properties/test_rendered_properties.py` hold the render.

The role renders four Kustomizations:

1. `karakeep-snapshot` snapshots `karakeep-data` before `karakeep` applies.
1. `karakeep-prepull` pulls the images beside it, and `karakeep` depends on both.
1. `karakeep` waits up to its 1200s `ROLLOUT_TIMEOUT`.
1. `karakeep-verify` then runs the archive pruner's gate (`k8s/roles/karakeep/CLAUDE.md`, *The
   pruner's gate Job runs once per revision*).

## The time-tagger image is built in this repo

`templates/Dockerfile.j2` builds it: one `uv pip install --system` layer over the pinned
`ghcr.io/astral-sh/uv` digest. The layer installs `karakeep_k8s_tagger_packages` from
`defaults/main.yml`. Nothing then writes the root filesystem, so the tagger runs as uid 1000 with
`readOnlyRootFilesystem: true`.

- A bump of a package or of the base digest moves the content tag. The `images` job of `promote`
  builds `ghcr.io/danielh2018/karakeep` and rolls the pods that run it. Renovate's dockerfile manager
  reads the digest in the `FROM` line.
- The image is named `karakeep`, not `karakeep-time-tagger`. The app pod's `wait-for-deps` init
  container runs it too, because it is the role's only image with a `python3` and no s6 init. Both
  init containers therefore run as uid 1000.
- A cold pull stays inside the rollout budget. The image is 91.3 MB in six layers, and its largest
  layer pulled from GHCR at 0.32-0.34 MB/s on 2026-10-18, so a cold pull takes about 270-290s.
  `karakeep-prepull` pulls it before `karakeep` applies.

`files/karakeep-time-tagger.py` is a fork of upstream's script, not a fetch at render time, because
CI renders every template on a machine that has never deployed. It carries its own logging and lists
`0-5m` in `TIME_TAGS`, a slot its estimate returns that upstream's list leaves out. `defaults/main.yml`
names the upstream commit it forked from. **Edit the script and its sha256 together:** the
`karakeep-time-tagger-script-matches-its-pinned-sha256` row of `tests/repo/_config_rows.py` holds it.

## The Authelia bypass covers public API paths only

The bypass covers `/api/v1/`, `/api/trpc/`, `/api/assets` and `/api/health`, deliberately public.
The browser extension and mobile app use Bearer tokens and cannot pass 2FA. They speak tRPC, not
the REST API.

- `/api/health` takes no token. It returns a constant body that the mobile app reads for its
  connection test and online indicator.
- `/api/version` stays behind Authelia, so the app's settings page cannot show the server version.
- `/api/auth/*` (next-auth's password login) stays behind Authelia on both names. A bypass of all of
  `/api/` would put the app password alone in front of it on the internet.
- The `.local` monitoring route, limited by ClientIP to monitor-bridge and the pod CIDR, bypasses
  only `/api/v1/users/me/stats`, the one path homepage's widget reads.

In this list "Authelia" covers the UI. The bypass paths are what a client without a browser can
reach.

## Sign-in accepts two origins

`AUTH_TRUSTED_ORIGINS` lists the two names the role routes, not upstream's `*`. The app signs in
through better-auth, which accepts a sign-in only from `NEXTAUTH_URL` and the origins in this
variable. `*` would mean whatever address the request arrived on. `k8s/roles/karakeep/builder.py`
sets `https://<hostname>.<domain>,https://<hostname>.local.<domain>`.

A browser that reaches the app by a LAN IP or any other name is refused, so add that origin if you
ever need it. The `karakeep-auth-trusted-origins-are-its-own-names` row in
`tests/k8s/rendered_properties/_image_property_rows.py` fails on a `*`, a missing variable or an
origin outside the `NEXTAUTH_URL` domain.

## The backend NetworkPolicies ship in this role

The app's `wait-for-deps` init container retries `karakeep-chrome:9222` and
`karakeep-meilisearch:7700` with no limit, and the namespace baseline admits neither path. A policy
in another role could leave the pod in Init forever with no restart count to read. The app only
degrades without meilisearch, so the init wait is the reason.

Each port and caller list is a `netpol_fences` item with `role_owned: true` on the role's
`containers_list` entry. `k8s/roles/karakeep/builder.py` renders each one.
`tests/services/apps/test_karakeep_backend_policies.py` pins the ports and that the builder writes
both files. `netpol_baseline_enforced` does not turn these two off: it is a netpol-baseline default,
which does not reach this role.

## A key rotation rolls meilisearch and the tagger; chrome is exempt

- `MEILI_MASTER_KEY` and `KARAKEEP_PYTHON_API_KEY` are env vars read once at container start. A
  rotation that rolled only the app would leave `karakeep-meilisearch` and `karakeep-time-tagger` on
  the old value. The renderer stamps its restart checksum on all three, because each reads a Secret
  of the role's render.
- `karakeep-chrome` reads no ConfigMap or Secret, so no karakeep edit restarts it mid-crawl. A
  `karakeep_k8s_chrome_image` bump still rolls it.

## Every container has a read-only root and named write paths

- **chrome** needs an emptyDir for every path headless chromium writes: `/tmp` (profile, crash dumps
  and the shm files that `--disable-dev-shm-usage` moves out of `/dev/shm`) and
  `/var/cache/fontconfig`. The fontconfig one fails quietly: chromium starts, logs
  `Fontconfig error: No writable cache directories` and rescans the fonts on every start. The
  `karakeep-chrome-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_workload_property_rows.py` guards it. Add a path to its
  `CHROME_WRITABLE_PATHS` when a chromium flag makes it write somewhere new.
- **The app and meilisearch** write to `/run` and `/tmp`. s6-overlay writes only under `/run`, and
  `S6_READ_ONLY_ROOT=1` changes only preinit's check that `/run` is writable. The app's workers,
  `yt-dlp`, `monolith`, `gs` and SQLite's temp store write temp files to `/tmp`. Meilisearch keeps
  its database under `WORKDIR /meili_data` and spills index builds to `/tmp`, including during a
  `MEILI_UPGRADE_DB` migration. Each `/tmp` is a disk emptyDir, not Memory, so temp files do not
  count against the memory limit. The `karakeep-read-only-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_read_only_path_property_rows.py` guards it.
- **The time-tagger** writes only `/tmp`: the bookmark cache `/tmp/bookmarks.temp` and the liveness
  stamp `/tmp/healthy`. The same row holds its `/tmp` emptyDir.
- **The app's `/run` is a Memory emptyDir.** The image ships `/run` owned by `node`. s6-overlay's
  preinit chowns `/run` to the container uid when the two differ, the container runs as root with
  every capability dropped, so the chown fails and the container exits 111. A root-owned emptyDir
  leaves preinit nothing to change. The `karakeep-run-is-an-emptydir` row of
  `tests/k8s/rendered_properties/_image_property_rows.py` guards it.

## What persists

- **`karakeep-data`** (`longhorn`, backed up, about 487M): the bookmark library, page snapshots and
  `db.db`.
- **`karakeep-meili`** (`longhorn-nobackup`, about 286M): the search index, with no backup, because a
  reindex rebuilds it from `db.db`.
- **The snapshot and revert pair** (`k8s/volume-snapshot` and `scripts/backup/volume_revert.py`)
  covers `karakeep-data` only. Reverting it alone leaves the search index out of step until a manual
  reindex.
- **Secrets** (SOPS keys, not values): `karakeep_meili_master_key`, `karakeep_anthropic_api_key` (as
  `OPENAI_API_KEY`) and `karakeep_python_api_key` (the tagger's).

## Why it works this way

- **2026-10-19.** A digest bump of the app image pulled from GHCR for 16.5 minutes and failed on a
  corrupt layer. Karakeep stayed down until the `settle` step of `promote` held the revision. The
  prepull Job exists because of it.
