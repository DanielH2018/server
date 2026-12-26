# bazarr — subtitle manager for the *arr stack

Bazarr pulls subtitles for the media Sonarr/Radarr manage. See repo-root `CLAUDE.md` for
shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=bazarr` gates the rollout
- **Image:** `ghcr.io/danielh2018/bazarr` (built here)
- **Route:** `bazarr.local.<domain>` (LAN only), Authelia one_factor
- **Claims:** `bazarr-config` (weekly -> B2 (default target)), `media-data` (not Longhorn
  (media-local))
<!-- /generated_from -->

- **Port:** 6767.
- **Storage:** `bazarr-config` PVC (`longhorn`, 1Gi) holds the database and subtitle paths.
  Also mounts the shared `media-data` claim (read/write, via subPath) for the files
  themselves.
- A Renovate automerge of its image bump runs no `land.sh`, so `promote`'s verify is its only
  gate.Flux applies this tag only after the authelia, media-volume and traefik Kustomizations are
  Ready. The Deployment is `Recreate`, so a change that rolls it takes the service down briefly.
- **The `bazarr-snapshot` Job snapshots `bazarr-config` before each revision applies**.
  The bazarr Kustomization depends on `bazarr-snapshot`, so a revision applies only
  after the snapshot is ready; `docs/deploy/flux-deploy-plane.md` lists the Job's checks. A failed
  revision that changes bazarr writes the stateful hold, and `promote` does not reset `prod`,
  because the failed image may already have migrated the database. Nothing reverts the claim
  on its own: the operator follows the revert runbook in `docs/recovery/drills/volume-snapshot-drills.md`.
  `k8s_autodeploy: true` still lets Renovate automerge the image bump, which is safe because a
  bad swap can be reverted to the snapshot.
- **`media-data` is neither snapshotted nor reverted** (`k8s_autodeploy_unreverted_claims`). It
  is a shared claim other roles also write; a revert can forget a subtitle file bazarr already
  wrote there, which is self-healing because bazarr checks existence before re-downloading.
- **Its snapshot and rollout.** The `bazarr-snapshot` Job takes the pre-apply snapshot. The
  Kustomization's `wait` holds the rollout.

## Notable

- `-lsNN` linuxserver tagging hides a breaking bump as a routine patch bump — the reason the
  `k8s/roles/bazarr/defaults/main.yml:k8s_autodeploy_reason` calls this out explicitly even
  after promotion.
- `k8s/roles/bazarr/builder.py:manifests` writes a fence that admits monitor-bridge to
  bazarr's API port on top of the netpol-baseline default set (traefik, prometheus, the two
  cni0 gateways) — without it monitor-bridge's health check gets refused. The caller list is
  `netpol_from` on bazarr's `containers_list` entry, rendered through
  `scripts/renderer/builders/edge.py:networkpolicy`
  (`scripts/renderer/template_filters/homepage_tiles.py:netpol_callers`).
- **Bazarr answers 400 to a Host header outside its allowed hosts list.** The list is
  `general.allowed_hosts`, set in the UI under Settings → Application → General → Host and
  stored on the `bazarr-config` PVC. Bazarr reads it from its config file alone, so no env var
  can carry it and nothing in this role sets it. It must hold the route's host: the entry's `hostname`
  (`bazarr`), then `.local.`, then the `domain` of `estate/vars.yml`, so
  `bazarr` followed by `.local.<domain>` with the domain filled in. It must also hold
  `bazarr.homelab.svc.cluster.local` (monitor-bridge dials
  it) and `localhost`. The probes send `localhost` through
  `scripts/renderer/builders/servarr.py:PROBE_HOST_HEADER`. Bazarr does not admit it on its own,
  so without that entry the liveness probe restarts the pod in a loop. An empty list turns the
  check off, and `BazarrHealthDegraded` then fires.
- **The root filesystem is read-only, and the image sets abc's uid.** On a read-only root the
  LSIO init skips the `usermod` that applies `PUID`. The media folders on `media-data` are mode
  2755 and owned by the estate uid, so bazarr must run as that uid to write subtitles beside
  them. `k8s/roles/bazarr/templates/Dockerfile.j2` therefore sets abc's uid and gid from the
  estate's `puid` and `pgid` at build time, as code-server's and home-assistant's images do.
  Changing either in the estate takes an image rebuild, which a content-tag change triggers.
  `/run` is a Memory emptyDir and `/tmp` a disk emptyDir; any other path bazarr writes outside
  `/config` and the media mount needs its own emptyDir.
  `tests/services/apps/test_arr_apps_run_read_only.py` holds both halves. The LSIO base pin
  lives in the Dockerfile's `FROM`, so a base bump is a Renovate PR on that file.

## Subtitle providers — PVC state that nothing checks

**Nothing in this role configures or checks providers.** Bazarr keeps the selection in its own
database on the `bazarr-config` PVC, so a grep of the tree proves nothing about the live set.
The role is retiring, so the daily providers check is gone; `verify(ctx)` in
`k8s/roles/bazarr/builder.py:verify` stays to empty `bazarr-verify`.

## Editing

- Manifests: `k8s/roles/bazarr/builder.py`. The Service and the IngressRoute come from
  `scripts/renderer/builders/edge.py:default_service` and
  `scripts/renderer/builders/edge.py:default_ingressroutes` —
  the route's hostname, port, Authelia gate and public opt-out are the `containers_list`
  entry's.
- **The route is LAN-only.** The entry in `k8s/services.yml` sets `public_route: false`,
  so no public name renders whatever `k8s_public_route` says. The operator ruled it:
  WireGuard covers remote use.
