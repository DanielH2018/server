# tdarr — retiring media transcoder

Tdarr transcoded the media library ahead of playback. The operator retired it on 2026-12-10,
because its flows called an Intel QSV plugin on daniel-box's AMD GPU and no job could
succeed. This role runs nothing. See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=tdarr` gates the rollout
- **Image:** `ghcr.io/haveagitgat/tdarr` (`tdarr_k8s_image`)
- **Route:** `tdarr.<domain>` · `tdarr.local.<domain>`, Authelia one_factor
- **Claims:** `tdarr-server` (weekly -> B2 (default target)), `tdarr-configs` (weekly -> B2
  (default target)), `media-data` (not Longhorn (media-local))
<!-- /generated_from -->

- **The Deployment renders at `replicas: 0`**
  (`k8s/roles/tdarr/templates/deployment.yaml.j2`). Do not scale it up: both flows use
  `Tdarr_Plugin_bsh1_Boosh_FFMPEG_QSV_HEVC`, and QSV does not work on the 780M.
- **The role stays only until Flux has pruned its verify objects.** Its verify
  Kustomization is `Orphan`, so its two templates under `templates/verify/` render empty, and its
  inventory prune deletes the Job, the ConfigMap and the ServiceAccount
  (`docs/deploy/flux-deploy-plane.md`, *Retiring a flux-owned service*). The renderer refuses
  an emptied main-kind template, so the Deployment stays. The next PR on #11744 removes the
  role and its `containers_list` entry once those objects read `NotFound`.
- **What it leaves behind.** The `tdarr-server` and `tdarr-configs` claims and their weekly
  B2 backups outlive the role; deleting them is operator-only
  (`docs/deploy/deploying.md`, *Retiring a k8s service*). Loki holds no Tdarr job in the 30
  days to 2026-12-10, so the retirement leaves no half-rewritten library file on `media-data`.
- **The flows** are recorded in `k8s/roles/tdarr/files/flow-0.json` and
  `k8s/roles/tdarr/files/flow-1.json`, and leave with the role.
