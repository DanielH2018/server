# janitorr — retired media library cleanup, replaced by maintainerr

janitorr deleted watched and old media through Sonarr and Radarr as free disk fell. The
`maintainerr` role replaced it, and this role runs nothing. See repo-root `CLAUDE.md` for
shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=janitorr` gates the rollout
- **Image:** `ghcr.io/schaka/janitorr` (`janitorr_k8s_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claim:** `media-data` (not Longhorn (media-local))
<!-- /generated_from -->

- **The Deployment renders at `replicas: 0`**
  (`k8s/roles/janitorr/templates/deployment.yaml.j2`). Do not scale it up: two deleters on one
  library act on each other's state, and sonarr's and radarr's fences no longer admit it.
- **The role stays only until Flux has pruned its verify objects.** The role's verify Kustomization,
  janitorr-verify, is an `Orphan` Kustomization, so its two templates under `templates/verify/` render empty, and its
  inventory prune deletes the Job, the ConfigMap and the ServiceAccount
  (`docs/deploy/flux-deploy-plane.md`, *Retiring a flux-owned service*). The renderer refuses an
  emptied main-kind template, so the Deployment and the `janitorr-config` Secret stay. Issue
  #11224 removes the role and its `containers_list` entry once those objects read `NotFound`.
- **What it leaves on disk** is listed in #11224: the `/data/media/leaving-soon` symlink tree,
  Jellyfin's two "Leaving Soon" libraries, and the `janitorr-keep` tags in Sonarr and Radarr.

## Retention rungs

`media-deletion` keys each expiration on free disk: a rung applies while free space is below
its key (`k8s/roles/janitorr/templates/config/application.yml.j2`). The rungs are 5, 10, 15, 20
and 25, and the 25 rung (movies 180d, seasons 240d) is the loosest.

DECIDED: the loosest rung is 25 because `/srv/media` shares daniel-box's root LV with
`/var/lib/longhorn`, and Longhorn stops scheduling on a disk below 25% available
(`storage-minimal-available-percentage: 25`). A 20 rung would not act until the LV is 80% used,
past that line. The LV cannot grow, because the VG has no free extents. Operator ruling
2026-10-22, #5806
(`k8s/roles/janitorr/templates/config/application.yml.j2:DECIDED: the loosest rung is 25`). The
`DiskHealthFailed` threshold of 75% used
(`hosts/components/k3s-host-checks/defaults/main.yml:k3s_disk_max_pct`) is Longhorn's floor too
and stays. Media tagged `janitorr-keep` is exempt from every rung.
