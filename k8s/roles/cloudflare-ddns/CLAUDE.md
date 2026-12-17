# cloudflare-ddns — keeps the apex, game-server and WireGuard Cloudflare A records pointed at the router's WAN IP

Runs `favonia/cloudflare-ddns` twice: one Deployment updates the **direct** (unproxied)
records, the other a **proxied** one behind Cloudflare's edge
(`k8s/roles/cloudflare-ddns/builder.py:manifests`). See repo-root `CLAUDE.md` for shared
conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=cloudflare-ddns` gates the rollout
- **Image:** `favonia/cloudflare-ddns` (`cloudflare_ddns_k8s_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Version-and-digest-pinned image**: the digest pins, and the version tag puts the version
  in a Renovate PR's title.
- **Secret** (a SOPS key, not a value): `cloudflare_dns_token`.
- **Flux applies it.** Its `containers_list` entry
  is in `k8s/services.yml`, so nothing applies it by hand, and a
  merged change reaches the cluster when `promote` publishes and verifies the next bundle. Both
  Deployments are `RollingUpdate`
  with one replica and no readinessProbe, so the Kustomization's `wait` reads a pod Ready as
  soon as its container starts.
- **The Secret substitutes from `homelab-cluster-vars`.** The key above is a `${<key>}`
  placeholder in the published render. Flux substitutes the values from the
  `homelab-cluster-vars` Secret, which it decrypts from `secrets/cluster-vars.sops.env`.
  The Kustomization depends on `cluster-vars`, so a rotated value is live before
  cloudflare-ddns reconciles. A rotation reaches the cluster only through `cluster_vars.py
  write`. The renderer stamps a restart checksum on both Deployments, so a changed token rolls
  both pods.
- **Its rollout.** The Kustomization's `wait` holds both Deployments' rollout. The restart
  checksum the renderer stamps on each `manifests_extra_rollouts` entry (below) rolls the pods.

## Notable

- Renders **two** Deployments (`cloudflare-ddns-direct`, `cloudflare-ddns-proxied`), neither
  named after the service.
  Both restart on a Secret change, because the renderer makes every workload that reads its
  own render's Secret a restart target
  (`scripts/renderer/tests/manifests/test_renderer_restart.py::test_cloudflare_ddns_two_deployments_each_get_the_annotation`).
  `k8s/roles/cloudflare-ddns/defaults/main.yml:manifests_extra_rollouts` also names both.
- Neither Deployment pushes a heartbeat, so the rules below are the only watch on them.
- favonia's image serves no metrics, so two rule families watch it and page.
  `CloudflareDdnsUnavailable` in observability's `pods` group
  (`k8s/roles/observability/files/rules/pods.yaml`) reads each Deployment's available
  replicas. `CloudflareDdnsDirectUpdateSilent` and `CloudflareDdnsProxiedUpdateSilent` in
  loki-homelab's `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml` fire when a pod logs none of "are already up to date",
  "Updated an outdated" or "Added a new" for 15 minutes. The pod name separates the two,
  because both containers are named `cloudflare-ddns`.
- One name's success line keeps an update-silent rule quiet while another name on the same
  pod fails, so `CloudflareDdnsUpdateFailing` in the same file reads favonia's failure lines
  from both pods. It fires on a second failed cycle in 15 minutes
  (`tests/services/alert_rules/test_pods_rule_literals.py::test_the_cloudflare_ddns_failure_rule_matches_favonia_failures_on_both_pods`).

## Editing

- Manifests: `k8s/roles/cloudflare-ddns/builder.py`, and the Secret in
  `k8s/roles/cloudflare-ddns/defaults/main.yml:render_secrets`.
