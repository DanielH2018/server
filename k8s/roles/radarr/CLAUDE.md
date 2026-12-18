# radarr — movie library manager

Radarr, part of the *arr stack. Imports by hardlinking from `/data/torrents` into
`/data/media`, so it mounts the whole `media-data` tree at `/data`
(`k8s/roles/radarr/defaults/main.yml:radarr_k8s_media_claim`) — a hardlink only works
when both paths share one mount.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=radarr` gates the rollout
- **Images:** `ghcr.io/danielh2018/radarr` (`radarr_k8s_image`), `ghcr.io/onedr0p/exportarr`
  (`radarr_k8s_exportarr_image`)
- **Route:** `radarr.<domain>` · `radarr.local.<domain>`, Authelia one_factor
- **Claims:** `radarr-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **The `-lsNN` linuxserver tag scheme** means a breaking bump can hide as a routine patch
  bump. The `exportarr` metrics sidecar (`radarr_k8s_exportarr_image`) is pinned in lockstep with
  sonarr and prowlarr — `tests/services/scraping/test_exportarr_sidecars.py::test_the_image_pins_stay_in_lockstep`
  enforces it.
- **Port:** 7878
- **Persists:** `radarr-config` PVC (`longhorn`, ~30Mi) — `radarr.db` holds the library and
  absolute root-folder paths. Also mounts `media-data` (`radarr_k8s_media_claim`), shared RWX.
- **striptracks** strips unwanted audio and subtitle tracks on import. The image built from
  `templates/Dockerfile.j2` carries its scripts and packages, because a read-only root skips
  `DOCKER_MODS`.
- **The root filesystem is read-only, and the image sets abc's uid** to the estate's, so
  radarr can import into the estate-owned movie folders. `k8s/roles/sonarr/CLAUDE.md` has the
  detail, since the Deployment shape is shared.
- **Flux applies it.** Its
  `containers_list` entry is in `k8s/services.yml`, so nothing applies it by hand, and a merged change
  reaches the cluster when `promote` publishes and verifies the next bundle. Its image-bump PRs
  therefore draw no `land-wait` and no `probe.py health` run. authelia, media-volume and traefik
  are flux-owned too, so the Kustomization lists them in `dependsOn`, and Flux applies this tag
  only after their Kustomizations are Ready. The Deployment is `Recreate`, so a change that rolls
  it takes the service down briefly.
- **The `radarr-snapshot` Job snapshots `radarr-config` before each revision applies**.
  The radarr Kustomization depends on `radarr-snapshot`, so a revision applies only
  after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. A failed
  revision that changes radarr writes the stateful hold, and `promote` does not reset `prod`,
  because the failed image may already have migrated the database. Nothing reverts the claim
  on its own: the operator follows the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
  `k8s_autodeploy: true` still lets Renovate automerge the image bump, which is safe for the
  same reason: a bad swap can be reverted to the snapshot.
- **`media-data` is neither snapshotted nor reverted** (`k8s_autodeploy_unreverted_claims`). A
  revert can desync import/rename history from files left in place, recoverable by a library
  rescan.
- **Its snapshot and rollout.** The `radarr-snapshot` Job takes the pre-apply snapshot, and
  the Kustomization's `wait` holds the rollout. arr-notification's seed Job in
  `radarr-verify` declares the Discord notification (*Notable*). The builder's two
  `role_file` reads of arr-notification are what make radarr a caller of it in
  `scripts/lib/k8s_role_callers.py:role_callers`.

## Notable

- **The rollout waits 360s, below the shared default.** It is sized from boots measured on
  2026-12-17, with a margin for a migration boot; the comment beside the value has the sum.
  `k8s/roles/radarr/defaults/main.yml:manifests_rollout_timeout` is the one place
  that budget is written, as a literal role default because the renderer reads Flux's
  `timeout` only from one. The Deployment's
  `progressDeadlineSeconds` reads it through `radarr_k8s_rollout_timeout` — see
  `k8s/roles/sonarr/CLAUDE.md` for why the deadline has to move with the budget.
- **`builder.py`'s `verify` writes arr-notification's seed Job.** The renderer emits it into
  `radarr-verify`, which holds only that Job and its `radarr-verify` ServiceAccount. The Job's
  pod carries `app: radarr-verify`, which radarr's `netpol_from` lists.
  `k8s/roles/arr-notification/CLAUDE.md` has the Job's design.
- **Radarr answers 400 to a Host header outside its Allowed Hosts list.**
  `scripts/renderer/builders/servarr.py:allowed_hosts_env` derives the list from the Service
  names and the routes, so a caller sends one of those as Host, never an IP. Radarr logs the
  rejection only at debug level, so a caller with another name fails quietly. A caller that
  cannot move adds its address through `allowed_hosts_extra` in `builder.py`, as sonarr's
  does. The probes send `Host: localhost`, which Radarr always admits.
- **Log churn, not log size, drives PVC growth** — `radarr_k8s_log_level`/`_log_rotate` cap
  upstream's noisier defaults; see `k8s/roles/sonarr/defaults/main.yml` for the shared
  rationale across all three *arr roles.

## Editing

- Manifest: `k8s/roles/radarr/builder.py`. Its Deployment is one call to
  `scripts/renderer/builders/servarr.py:deployment`, which sonarr and lidarr call too.
  Change the body there; change an argument here. `servarr.py`'s docstring says why
  prowlarr is not a caller.
