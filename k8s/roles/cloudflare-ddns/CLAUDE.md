# cloudflare-ddns — keeps the apex, game-server and WireGuard Cloudflare A records pointed at the router's WAN IP

Runs one `favonia/cloudflare-ddns` Deployment for the proxied apex record and the DNS-only
`valheim` and `wireguard` records (`k8s/roles/cloudflare-ddns/builder.py:deployment`). See
repo-root `CLAUDE.md` for shared conventions.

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
- The Deployment is `RollingUpdate` with one replica and no readinessProbe, so the
  Kustomization's `wait` reads the pod Ready as soon as its container starts.
- **The Secret substitutes from `homelab-cluster-vars`.** The key above is a `${<key>}`
  placeholder in the published render. Flux substitutes the values from the
  `homelab-cluster-vars` Secret. The Kustomization depends on `cluster-vars`, so a rotated
  value is live before cloudflare-ddns reconciles, and the restart checksum rolls the pod.
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, has the steps.
- **Its rollout.** The Kustomization's `wait` holds the Deployment's rollout. The restart
  checksum the renderer stamps on it (below) rolls the pod.

## Notable

- The Deployment restarts on a Secret change, because the renderer makes every workload that
  reads its own render's Secret a restart target
  (`scripts/renderer/tests/manifests/test_renderer_restart.py::test_the_stub_and_placeholder_renders_of_a_flux_owned_tag_carry_the_same_value`).
- **`PROXIED` is `is(<domain>)`, which is true for the apex alone.** It applies to a record the
  updater creates. A record that exists keeps its proxy status.
- **`DELETE_ON_STOP` stays unset**, which is `false`, so stopping the pod deletes no record.
- The Deployment pushes no heartbeat, so the rules below are the only watch on it.
- favonia's image serves no metrics, so two rule families watch it and page.
  `CloudflareDdnsUnavailable` in observability's `pods` group
  (`k8s/roles/observability/files/rules/pods.yaml`) reads the Deployment's available
  replicas. `CloudflareDdnsUpdateSilent` in loki-homelab's
  `k8s/roles/loki-homelab/files/rules/homelab-logs.yaml` fires when the pod logs none of
  "are already up to date", "Updated an outdated" or "Added a new" for 15 minutes.
- One name's success line keeps the update-silent rule quiet while another name fails, so
  `CloudflareDdnsUpdateFailing` in the same file reads favonia's failure lines. It fires on a
  second failed line in 15 minutes
  (`tests/services/alert_rules/test_pods_rule_literals.py::test_the_cloudflare_ddns_failure_rule_matches_favonia_failures_on_the_updater_pod`).

## Editing

- Manifests: `k8s/roles/cloudflare-ddns/builder.py`, and the Secret in
  `k8s/roles/cloudflare-ddns/defaults/main.yml:render_secrets`.
