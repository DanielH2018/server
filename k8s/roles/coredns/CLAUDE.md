# coredns — cluster DNS, derived from k3s's bundled addon

CoreDNS's Deployment, the `kube-dns` Service, its RBAC and the `Corefile` key of the `coredns`
ConfigMap
(`k8s/roles/coredns/tests/test_coredns_render.py::test_the_configmap_carries_only_the_corefile_key`). Every pod resolves names through it, and so do Flux's own controllers, which fetch
the bundle from GHCR. A bad apply here stops name resolution, and host probes stay green.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=coredns` gates the rollout
- **Image:** `rancher/mirrored-coredns-coredns` (`coredns_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- The `.skip` marker that stops k3s reconciling its addon is the `homelab-daniel-box` package's
  (`hosts/components/k3s-server/`). On a rebuilt cluster the marker goes back only once Deployment
  `coredns` exists: `docs/deploy/host-packages.md`, *Rebuilding daniel-box*, has that step.
- **The builder is derived, not vendored.** `builder.py` comes from k3s's `manifests/coredns.yaml`
  at `k3s_version`, with each `%{...}%` placeholder written as the value k3s substitutes here.
  That file is not YAML until k3s substitutes it, so no byte-for-byte copy can render and no
  sha256 pin or `vendor_manifest.py` refresh applies. A k3s bump refreshes the builder by hand
  (`docs/recovery/upgrades/k3s-upgrade.md`).
- **`coredns_image` is a pin, not a Renovate target.** The k3s addon stopped reconciling the
  image when the marker went in. `renovate.json` disables Renovate for this key.
  `hosts/tests/k3s/test_coredns_image_follows_bundled_manifest.py` holds the pin to an excerpt of
  the bundled manifest, labelled with the k3s version it came from, plus the tag's digest. The
  test records that digest per tag in `_DIGESTS`, so an excerpt naming a new tag fails until a
  k3s bump records the new digest (`docs/recovery/upgrades/k3s-upgrade.md`).
- **It runs two replicas.** The hostname spread (`DoNotSchedule`, `maxSkew 1`) puts one on each
  node, so a roll or a daniel-box reboot leaves a resolver serving. With daniel-server down the
  second pod stays Pending, and the rollout reads as not fully available. Both replicas read
  one ConfigMap, so a bad Corefile still breaks both.
- **The ConfigMap declares only `Corefile`.** k3s's node controller writes `NodeHosts` and
  keeps writing it, so Flux must never declare that key.
  `tests/test_coredns_render.py` holds the one-key rule and the Corefile's named members.
- **The Corefile forwards to Pi-hole first.** `coredns_upstreams` lists the `pihole-dns` cluster
  IP first, then two public resolvers, under `policy sequential`. The cluster IP, not the LAN
  VIP, avoids `externalTrafficPolicy: Local` blackholing. A SERVFAIL or REFUSED answer moves the
  query to the next resolver (`failover`), because a Pi-hole whose unbound is broken still answers
  and so stays healthy. Pi-hole answers a blocked name with a normal reply, so blocking holds
  (`k8s/roles/coredns/tests/test_coredns_render.py::test_a_corefile_that_passes_on_a_servfail_is_flagged`).
- **`clusterIP` is `coredns_cluster_ip`**, the address the cluster already holds, because the
  field is immutable. `tests/staging/test_staging_egress_fence.py` holds it inside
  `k3s_service_cidr`.
- **A Corefile edit never rolls the pod.** The builder's `NO_RESTART` names the
  Deployment with its reason, so the renderer stamps no restart annotation on the pod template. The `reload` plugin re-reads the file.
- **The tag renders `prune: false` and is forward-only** (`flux_prune: false`,
  `flux_forward_only: true`, each with its `DECIDED:` marker in `defaults/main.yml`). A render
  that drops an object leaves it serving, and a failed revision holds rather than resets `prod`
  into a fetch that needs the DNS that just failed.
  `tests/k8s/flux/test_plumbing_tags_never_prune.py::test_a_plumbing_tag_is_never_pruned`
  holds `flux_prune: false`.
- **The role is untiered**, because its pod keeps `system-cluster-critical`, which
  `tier: platform` would lower. CoreDNS at zero replicas stops cluster DNS, and Flux then cannot
  fetch the bundle that restores it. `_SYSTEM_TIER` in `tests/k8s/workloads/test_pod_template_hygiene.py` records the
  class.
- **The pod template differs from the k3s addon in four fields**, each forced by a
  fleet guard: `enableServiceLinks: false`, the pod-level `runAsNonRoot: true` with
  `runAsUser: 65532`, `limits.cpu: "1"`, and `drop: [ALL]` where upstream spells `all`. The
  pinned image declares `USER 65532:65532`, so the uid pin asserts what it already does.
- **The break-glass is in `docs/recovery/upgrades/k3s-upgrade.md`** (**operator-only**): annotate the CoreDNS
  objects `kustomize.toolkit.fluxcd.io/reconcile=disabled`, apply the last-good render by hand,
  then fix forward. `probe.py landing` lists any CoreDNS object still carrying the annotation.
