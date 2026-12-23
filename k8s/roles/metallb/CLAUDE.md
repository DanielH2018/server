# metallb — the LoadBalancer announcer and its address pools

MetalLB's controller, its speaker DaemonSet and its CRDs
(`k8s/roles/metallb/files/upstream/metallb-native.yaml`), plus the two address pools and the
L2Advertisement (`k8s/roles/metallb/builder.py:manifests`) that announce every
LoadBalancer VIP (Traefik's edge, Pi-hole's DNS, Mosquitto, Jellyfin's LAN address, wg-easy
and Valheim). A bad apply here takes the edge and DNS offline together while host
probes stay green.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=metallb` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- A rebuilt cluster gets it from the `metallb` Kustomization at step 6 of
  `docs/deploy/flux-deploy-plane.md`'s *Bootstrapping Flux on a rebuilt cluster*.
- **The workloads are `files/upstream/metallb-native.yaml`**, upstream's file byte for byte,
  pinned by `k3s_metallb_version` and the `metallb_vendored_manifests` item in
  `defaults/main.yml`. `scripts/dev/vendor_manifest.py` checks the pin and refreshes the copy.
  The refresh command sits above the pin. No render may fetch a URL.
- **Merging a bump of `k3s_metallb_version` is the upgrade** (operator ruling 2026-10-16). Put the
  refreshed file in the bump's PR, and keep that PR to this role and docs. In its body, name each
  object upstream dropped, with the **operator-only** delete it needs. Merge it through `land.sh`,
  which first runs `uv run python scripts/deploy_tools/runbook_gates.py metallb-upgrade`:
  `DEPLOY_HOLD` must read `none`, and every node must be Ready. Afterwards, test a VIP from a host
  that is not the announcer.
- **Never revert the pin.** MetalLB's CRDs carry a conversion webhook, so the version never runs
  backwards. *Forward-only tags* in `docs/deploy/flux-deploy-plane.md` has the way out of the hold a
  failed bump leaves.
- **The file declares the `prometheus.io/port` and `prometheus.io/scrape` pod-template
  annotations** on the controller and the speaker. Only `kubectl-client-side-apply` owns them
  live, so a vendored file without them would remove them and roll every MetalLB pod at the
  next promote.
  `tests/k8s/edge/test_metallb_vendored_manifest.py::test_the_vendored_file_declares_the_prometheus_template_annotations`
  holds them.
- **The file declares no `caBundle` and no data for the `metallb-webhook-cert` Secret.** The
  controller writes both at runtime, and under server-side apply a field the render does not
  declare stays with the controller, so no patch may declare either.
- **Two patches give the controller and the speaker `homelab-critical`, requests and a CPU limit,
  and no memory limit**, `files/patches/controller.yaml` and `files/patches/speaker.yaml`.
  An OOM kill would drop the load balancer, so the operator ruled that neither
  container gets a memory limit. Each patch sets `priorityClassName` and `resources` only.
  Upstream ships both with no `resources`, so their pods would run BestEffort, the kubelet's first
  eviction under memory pressure, and an evicted speaker drops the node's announcements.
  Without a class the pods sit at priority 0, so a full node evicts them before every app that
  has one, and a replacement pod cannot preempt an app to get its memory.
  `tests/k8s/edge/test_metallb_vendored_manifest.py::test_each_metallb_workload_runs_at_homelab_critical`
  holds the class.
  `tests/k8s/workloads/test_namespace_resource_defaults.py` holds every key but `limits.memory` on both
  containers, and exempts `limits.memory` under a `DECIDED:` marker.
  A kustomize patch cannot read a variable, so
  `tests/k8s/edge/test_metallb_vendored_manifest.py::test_each_patch_requests_its_defaults_value`
  holds each memory request equal to `k3s_metallb_controller_memory_request` or
  `k3s_metallb_speaker_memory_request`, and
  `tests/k8s/edge/test_metallb_vendored_manifest.py::test_no_metallb_workload_runs_besteffort`
  fails a render that leaves either workload without a request. Changing the class, a request
  or a limit rolls the speakers, which blips every VIP while the primary node's speaker restarts.
- **The tag renders `prune: false`** (`flux_prune: false`, with the `DECIDED:` marker beside
  it in `defaults/main.yml`). A render that drops a CRD would make Flux delete every pool and
  advertisement of its kind. The cost: an object removed from the render stays live until the
  operator deletes it (**operator-only**).
- **The tag is forward-only** (`flux_forward_only: true` in `defaults/main.yml`). When a
  revision that changes it fails, `promote` writes `DEPLOY_HOLD` and leaves `prod` where it
  is, because a reset would re-apply an older vendored file over upgraded CRDs.
  `tests/k8s/flux/test_forward_only_tags.py` holds the flagged roles equal to its
  `PLAN_FORWARD_ONLY` set.
- **`NEVER_SHED` names the tag** in `scripts/renderer/template_filters/service_tier.py`. The role is
  untiered, and the lost-node break-glass must not scale the announcer down.
  `tests/k8s/workloads/test_shed_set_is_derived_from_tier.py::test_never_shed_matches_the_untiered_roles_that_never_prune`
  holds the set equal to the untiered roles that set `flux_prune: false`.
- **`k3s_metallb_pool` is defined here**, and `tests/repo/docs/test_lan_facts_have_one_source.py`
  exempts this file for it. `k8s/roles/metallb/builder.py:l2_advertisement` carries the
  `DECIDED:` and `PERMANENT` comments: the L2Advertisement announces from `k8s_primary_node`
  alone, and every VIP-backed workload's `nodeSelector` is the same variable.
  `tests/k8s/edge/test_vip_pins.py::test_announcement_and_the_primary_node_variable_agree`
  holds the two halves together.
- **The pools apply through MetalLB's validating webhook** (`failurePolicy: Fail`). On a fresh
  cluster the first apply of the pools can fail until the controller serves the webhook, and
  Flux retries until the controller is Available.
