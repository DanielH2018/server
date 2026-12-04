# Karakeep image and pre-pull record

This page keeps the incident and the measurements behind two rules in `k8s/roles/karakeep/CLAUDE.md`: the `karakeep-prepull` Kustomization and the in-cluster time-tagger image.

## Why the images are pulled before the old pod stops

`karakeep` and `karakeep-meilisearch` are `Recreate` Deployments. On 2026-10-19 a digest bump of the 511 MB app image pulled from GHCR for 16.5 minutes and failed on a corrupt layer. Karakeep stayed down from the apply until the `settle` step of `promote` held the revision (#5778).

The `karakeep-prepull` Kustomization is the fix. Its one Job runs every image the four Deployments pull, and `flux_prepull_timeout: 4500s` bounds it. The Job copies the pods' preferred affinity for daniel-server, so a pod the scheduler sends elsewhere still pays a cold pull inside the 1200s rollout budget. `k8s/roles/karakeep/defaults/main.yml` has the measurements.

## The time-tagger image pull cost

The in-cluster time-tagger image is 91.3 MB in six layers. On 2026-10-18 its largest layer (28.2 MB) pulled from GHCR at 0.32-0.34 MB/s, so a cold pull takes about 270-290s. That is inside the 1200s rollout budget.
