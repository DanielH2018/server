# pi-peer-backup — the last copy of daniel-pi's old VPN folder, until the role is removed

The role renders one claim, `pi-peer-backup-data`, and no workload. The claim holds the copy a
nightly CronJob made of the Pi's wg-easy folder, private keys included. The encrypted secrets
that `hosts/components/pi-wireguard/` reads hold the same keys, so nothing needs the copy
([ADR-0052](../../../docs/adr/0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md)).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=pi-peer-backup` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `pi-peer-backup-data` (weekly -> B2 (default target))
<!-- /generated_from -->

## The role is retiring: remove it once the objects below read NotFound

This render is the first half of *Retiring a flux-owned service* in
`docs/deploy/flux-deploy-plane.md`. `k8s/roles/pi-peer-backup/builder.py:verify` keeps the
`pi-peer-backup-verify` Kustomization with no object in it, so Flux prunes the gate Job.

The second half removes this role and its `k8s/services.yml` entry. Land it only after
`kubectl -n homelab get cronjobs,jobs` lists no `pi-peer-backup` object. Flux never prunes the
claim, so the operator deletes it by hand.
