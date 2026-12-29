# n8n — Workflow automation

n8n with an external task runner in its own Deployment
(`runners_deployment` in `k8s/roles/n8n/builder.py`). See repo-root `CLAUDE.md`.

Its two images are built from `k8s/roles/n8n/templates/Dockerfile.j2`,
`k8s/roles/n8n/templates/Dockerfile-runners.j2` and
`k8s/roles/n8n/templates/config/n8n-task-runners.json.j2`.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=n8n` gates the rollout
- **Images:** `ghcr.io/danielh2018/n8n` (built here), `ghcr.io/danielh2018/n8n-runners` (built
  here), `alpine` (`k8s_alpine_image`)
- **Route:** `n8n.<domain>` · `n8n.local.<domain>`, Authelia two_factor
- **Claims:** `n8n-data` (weekly -> B2 (default target)), `n8n-export` (daily -> R2),
  `n8n-files` (weekly -> B2 (default target))
<!-- /generated_from -->

- `k8s_autodeploy: false` stops Renovate's automerge of a base-digest bump.
- **`n8n-data` is snapshotted before each new revision** (`k8s_autodeploy_snapshot_pvcs`),
  because an n8n update runs a one-way database migration. A failed deploy that changes n8n
  then holds for the operator and does not reset `prod` (`docs/deploy/flux-deploy-plane.md`,
  *Snapshot roles hold without a reset*). The snapshot sits on the same volume, so it covers
  a bad update and not a lost disk. `n8n-files` has no snapshot, so a revert of `n8n-data`
  can leave the two out of step.
- **Built by CI.** The promote workflow's `images` job builds both images and pushes
  `ghcr.io/danielh2018/n8n` and `ghcr.io/danielh2018/n8n-runners` under their content tags. A
  changed build input moves the `sha-…` tag, so the pod template changes and Flux rolls the
  pod. Both pull with `imagePullPolicy: IfNotPresent`.
- **The new images are pulled before the old pod stops.** `n8n` is `Recreate`, and a base
  bump re-pulls about 465 MB from GHCR. GHCR served it at 0.15-0.36 MB/s on 2026-10-17 and at
  44-98 MB/s on 2026-10-24. The budget is sized for the slow rate, so the role sets
  `flux_prepull_timeout: 3600s`. The render adds the `n8n-prepull` Kustomization, and `n8n`
  depends on it. Its one Job runs all three images the two Deployments pull: n8n, n8n-runners
  and the runners' `alpine` init container. The Job copies the pods' placement, a
  *preferred* node affinity for daniel-box, so the Job and both pods usually land there but
  are not guaranteed to. A pod the scheduler sends to daniel-server after the Job ran pays the
  cold pull inside the 600s rollout budget. Pinning both to daniel-box with a required
  affinity would close that gap, at the cost of no failover while daniel-box is down; that
  is an operator choice this role has not made. `defaults/main.yml` has the measurements, and
  `docs/deploy/flux-deploy-plane.md`, *The pre-pull Job*, has the mechanism.
- **Its builds and checks.** The `images` job builds both images, and the Kustomization's
  `wait` holds the rollout. The `n8n-verify` Job runs the broker-isolation probe.
- **Base images:** each Dockerfile is `FROM` the upstream `:stable` channel tag with a digest
  beside it. Renovate bumps the digest, the tag holds the channel, and no `*_image:` var names
  an upstream image. A merged bump moves both content tags, and `promote` builds and rolls
  them.
- **Host:** daniel-box · **Port:** 5678 · **Depends on:** traefik, authelia
- **Network:** the cluster pod network. The broker binds `0.0.0.0:5679` (n8n has no
  per-interface bind option), so the `n8n-broker` NetworkPolicy in
  `k8s/roles/n8n/builder.py:networkpolicy` is what fences 5679 to `app: n8n-runners`.
  The same policy fences 5678 to `app: traefik`, `app: monitor-bridge` and
  `app: freshrss-feed-cache`, which forwards only its feeds' webhooks. No other pod can reach
  the web port and skip Authelia, CrowdSec and the rate-limit.
  The `n8n-verify` Job (`k8s/roles/n8n/builder.py:verify_job`, running `files/n8n_verify.py`)
  verifies both fences after every apply; Flux runs it in the `n8n-verify` Kustomization once
  `n8n` reads Ready. `n8n_runner_auth_token` is the second layer, not the only one.
  `verify_job`'s docstring carries the Job's caller census.
- **A Code node reaches the internet and the broker, and nothing on the LAN or in the cluster.**
  The `n8n-runners-egress` policy sets that. An HTTP Request node runs in the `n8n` pod, which
  has no outbound limit, so a workflow that calls a LAN service uses one.
  `tests/k8s/edge/test_app_egress.py::test_a_public_address_is_admitted_and_a_private_one_is_not`
  holds the ranges.
- **Config in:** `defaults/main.yml` — images, sizing, claims and the automerge stance. The
  `containers_list` entry in `k8s/services.yml` selects the role, and
  carries deploy metadata only.

## Notable

- **`n8n-runners` executes arbitrary workflow code** — the resource cap on it is the main DoS
  guard. It reaches the broker at `n8n:5679` over the pod network, using
  `n8n_runner_auth_token` behind the `n8n-broker` NetworkPolicy.
- **Every n8n route carries Authelia, `/webhook/` included.** FreshRSS reads its feeds from n8n
  through the feed-cache inside the cluster (`k8s/roles/freshrss/CLAUDE.md`). A webhook that an
  outside service calls needs `bridge_bypass_prefixes` on the entry in `k8s/services.yml`.
- Update both images by merging a change to their build inputs. The
  runners image `COPY`s exactly one file, `n8n-task-runners.json.j2`, staged via
  the `image_builder_context` of its `image_builder_builds` entry; the context key must match the `COPY` path exactly.
- **The one npm package both images add, `fuzzball`, is pinned by exact version**. One renovate.json regex manager reads both pins over the npm datasource and opens a
  manual PR in its own `n8n fuzzball` group; a merged bump moves both content tags, and
  `promote` builds and rolls them. `tests/services/apps/test_n8n_build_is_pinned.py` refuses a bare or
  ranged install in either Dockerfile and asserts the manager's matchString finds both pins.
- **The runners image installs fuzzball outside the runner's own tree.** A `pnpm add` inside
  `/opt/runners/task-runner-javascript` prunes everything its `package.json` does not declare,
  `@n8n/di` included, so `Dockerfile-runners.j2` adds fuzzball in `/opt/runners/extra-js` and
  links it into the runner's `node_modules`. The Dockerfile's comment has the measurements.
- **DR / encryption key:** the credential-encryption key lives in n8n's `config` file and
  the encrypted credentials in `database.sqlite`, both under `/home/node/.n8n` on the `n8n-data` PVC
  (`n8n_k8s_claim`), which the Deployment mounts at `/home/node/.n8n`, so Longhorn backs them
  up together. Deliberately **NOT** also pinned in SOPS: losing the claim loses both, so a
  SOPS copy of the key would have nothing to decrypt, and setting `N8N_ENCRYPTION_KEY` to
  anything but the on-disk key crashes n8n. Don't "harden" this by adding it to secrets.

## Community node packages are PVC state this repo cannot describe

`N8N_COMMUNITY_PACKAGES_ENABLED=true` in `k8s/roles/n8n/builder.py:deployment`, with
the two sibling scope flags set beside it; the builder carries the reasoning for each.

n8n npm-installs each package under `/home/node/.n8n/nodes`, a child of the `n8n-data` PVC, so
a package survives a restart, a rebuild and a redeploy — and **nothing in this repo records
which packages are installed**. A fresh claim starts with none, and the workflows that used
them break at run time — the same class of state as the encryption key above.

Listing them is an operator's job, in **Settings → Community nodes**; a session cannot, because
`kubectl exec` is refused to the read-only ServiceAccount and n8n's owner login sits on top of
Authelia. `docs/services/n8n-community-packages.md` has the whole account.

The `n8n-export` CronJob below does not cover this. It exports workflow definitions only, so a
restored workflow that uses a community node still needs the package reinstalled.

## Every container runs on a read-only root filesystem

- **n8n writes only to its mounts.** `/home/node` and `/tmp` are emptyDirs, and the `n8n-data`
  PVC mounts over `/home/node/.n8n` inside the first. npm's cache for a community-node install
  lands in `/home/node/.npm`, and SQLite writes the startup VACUUM's temp copy of the database
  to `/tmp`, so `/tmp` stays a disk emptyDir: a Memory medium would charge that copy to the
  memory limit.
- **The runners write to `/home/runner` and `/tmp`.** `/home/runner` is each runner's `workdir`
  in `templates/config/n8n-task-runners.json.j2`. A Code node that writes anywhere else fails
  with `EROFS`.
- **`wait-for-broker` needs no mount**, because `nc -z` writes nothing.
- A path a new n8n release writes outside these mounts needs its own emptyDir. The
  `read-only-write-paths-are-emptydirs` row of
  `tests/k8s/rendered_properties/_read_only_path_property_rows.py` holds the list.

## The nightly workflow export (the autonomous-role contract)

The `n8n-export` CronJob (`k8s/roles/n8n/builder.py:export_cronjob`) runs
`n8n export:workflow --all --pretty --separate` at 02:00 UTC each night, and once per role
revision as a gate Job in `n8n-verify`. It writes one JSON file per workflow to the
`n8n-export` claim, which the daily R2 backup at 03:30 UTC picks up (ADR 0007). A workflow
can then be read, diffed or imported with `n8n import:workflow` without the `n8n-data`
claim. The repo is public and an export carries `/webhook/` paths, so the export goes to no
git repository.

- **It writes only `/export/workflows` on the `n8n-export` claim.** It exports to
  `/export/workflows.next` and replaces `/export/workflows` only when the CLI exits 0. A
  failed run keeps the last good export, and a deleted workflow's file goes at the next run.
  It never runs `export:credentials`, and the credentials stay encrypted in `n8n-data`
  (`k8s/roles/n8n/tests/test_n8n_export.py::test_a_failed_export_keeps_the_previous_one`,
  `k8s/roles/n8n/tests/test_n8n_export.py::test_a_deleted_workflow_leaves_the_next_export`,
  `k8s/roles/n8n/tests/test_n8n_export.py::test_the_export_takes_every_workflow_and_no_credentials`).
- **The CLI never opens the live database.** The Deployment's `Recreate` comment holds
  that two n8n processes on one SQLite file corrupt it, and a CLI can take the file's locks
  or run migrations. So the pod mounts `n8n-data` read-only at `/n8n-data`, copies
  `database.sqlite` and its `-wal` twice, and uses the copy only once both passes match.
  `N8N_USER_FOLDER` points the CLI at the copy. Six passes that never match fail the run.
  The `config` file that holds the encryption key is not copied
  (`k8s/roles/n8n/tests/test_n8n_export.py::test_the_cli_writes_a_copy_and_never_the_live_database`,
  `k8s/roles/n8n/tests/test_n8n_export.py::test_a_database_that_never_holds_still_fails_the_run`,
  `k8s/roles/n8n/tests/test_n8n_export.py::test_the_export_reads_n8n_data_read_only_and_writes_the_export_claim`).
- **It runs on n8n's node.** `n8n-data` is ReadWriteOnce, so a required podAffinity to
  `app: n8n` puts the pod there, and the pod's own label is `app: n8n-export`
  (`k8s/roles/n8n/tests/test_n8n_export.py::test_the_export_runs_beside_n8n_and_is_not_selected_as_n8n`).
  While n8n is down the pod stays Pending until its
  `n8n_k8s_export_deadline_seconds` deadline fails it.
- **Its pod sets `fsGroup: 1000`.** The fresh `n8n-export` claim needs it to be writable.
  The kubelet applies no fsGroup to the read-only `n8n-data` volume.
- **It logs only a file count.** The CLI's own output names workflows and webhook paths.
- **A failed or stale export alerts.** In the observability role's `files/rules/pods.yaml`,
  `CronJobFailed` fires 3 hours after a scheduled run that has not succeeded, and `CronJobStale`
  fires when the CronJob has not succeeded in 72 hours.

## Every digest bump appends a row to `base-pin-history.tsv`

The `FROM`s pin a channel tag with a digest beside it, so a bump changes 64 hex characters and
no version string, and the diff cannot show which way the version moved. Renovate can propose
the digests of an older version over the running one, a downgrade that passes every check
unless someone resolves each digest by hand.

`base-pin-history.tsv` records the version behind each adopted digest, append-only; its header
carries the registry commands for resolving one.
`scripts/tests/test_renovate_dockerfiles.py` fails until the row is appended, and fails again
if a version decreases with no `DOWNGRADE-ACK:` note; what it forbids is a SILENT decrease.

## Editing

- Images: `k8s/roles/n8n/templates/Dockerfile.j2`, `k8s/roles/n8n/templates/Dockerfile-runners.j2`
  - `k8s/roles/n8n/templates/config/n8n-task-runners.json.j2`
