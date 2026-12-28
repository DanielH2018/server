# vaultwarden — the claim of a retired app

See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=vaultwarden` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `vaultwarden-data` (daily -> R2)
<!-- /generated_from -->

## Notable

- **The role renders `vaultwarden-data` and no workload.** The app was removed on 2026-12-28.
  The operator decides separately whether the stored data goes.
- **The claim stays declared so that its backups stay where they are.** A `longhorn` claim on no
  tier list moves to the daily B2 group (`k8s/roles/longhorn-reconcile/CLAUDE.md`), and the
  tier tests refuse a listed claim that no role renders.
- **To delete the data**, follow *Retiring a flux-owned service* in
  `docs/deploy/flux-deploy-plane.md`: a PR removes this role and its `k8s/services.yml` entry,
  then the operator deletes the claim and the volume's backups on R2.
