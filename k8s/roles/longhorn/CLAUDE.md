# longhorn — the storage control plane and the `longhorn` StorageClass

Longhorn's manager DaemonSet, its CRDs, its admission webhook and driver deployer
(`k8s/roles/longhorn/files/upstream/longhorn.yaml`), and the ConfigMap that tells the manager
which `longhorn` StorageClass to create (`k8s/roles/longhorn/files/patches/longhorn-storageclass.yaml`).
Every PVC in the cluster but `media-data` binds through it; that one claim binds a static PV of
the `media-local` class (`k8s/roles/media-volume/defaults/main.yml:media_volume_storage_class`).
A bad apply here detaches volumes under every stateful service while host probes stay green.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- A rebuilt cluster gets it from the `longhorn` Kustomization at step 6 of
  `docs/deploy/flux-deploy-plane.md`'s *Bootstrapping Flux on a rebuilt cluster*. The
  `longhorn-backup` Kustomization depends on it and creates the backup targets once it reads
  `Ready`.
- **The workloads are `files/upstream/longhorn.yaml`**, upstream's file byte for byte, pinned by
  `k3s_longhorn_version` and the `longhorn_vendored_manifests` item in `defaults/main.yml`.
  `scripts/dev/vendor_manifest.py` checks the pin and refreshes the copy. The refresh command
  sits above the pin. No render may fetch a URL.

## Editing: a bump is the upgrade, a Setting edit is live, and a removed object stays until the operator deletes it

- **Merging a bump of `k3s_longhorn_version` is the upgrade.** `land.sh`
  runs the `longhorn-upgrade` gates before it merges, Longhorn supports no downgrade and one
  minor per hop, so read `docs/recovery/upgrades/longhorn-upgrade.md` before you bump the pin.
- **The engine-upgrade limit stays above 0.** Upstream ships `0`, which leaves engines on the old
  image after an upgrade, and this repo sets `3`.
  `tests/longhorn/test_engine_upgrade_limit_is_positive.py::test_a_zero_limit_is_flagged`
  fails a render that sets `0`, and `docs/recovery/upgrades/longhorn-upgrade.md` step 4 relies on it.
- **A change to a Setting is a change to the live value once the tag promotes.** A hand patch is
  reverted at the next reconcile. To fire the integrity check early, land a one-shot schedule
  and then its revert (the comment on `k3s_longhorn_snapshot_data_integrity_cronjob` has the
  reason).
- **The file declares no `caBundle`, no webhook configuration and no Secret.** Under
  server-side apply a field the render does not declare stays with the controller that writes
  it, so the role needs no patch for a runtime-written field.
- **The tag renders `prune: false`** (`flux_prune: false`, with the `DECIDED:` marker beside it
  in `defaults/main.yml`). A render that dropped a CRD would make Flux delete every Volume of
  its kind. The cost: an object removed from the render, or retired by a later release, stays
  live until the operator deletes it (**operator-only**).
- **A StorageClass whose parameters change needs an operator delete.** StorageClass parameters are
  immutable, and no automation deletes the class when its parameters differ. If the manager does not
  replace a class whose ConfigMap changed, the fix is an **operator-only** delete of the class,
  which the manager recreates from the ConfigMap.
- **`ROLLOUT_TIMEOUT` is `10m`** (`builder.py`). The DaemonSet rolls one
  pod at a time, so a roll is two pod starts in sequence. Both pods restarting at once with the
  image cached measured 36s on 2026-10-22, which is one pod's start. A version bump also cold-pulls the image on each node in turn,
  and the Kustomization's `wait: true` waits for the driver deployer and both Deployments too.
  A timeout on this forward-only tag writes `DEPLOY_HOLD`, so the value carries that headroom.

## The patches hold the values; a class with a secret parameter needs two patches removed first

- **Ten patches change upstream objects**, all under `files/patches/`. The renderer lists them
  as the Kustomization's `patches:`, and each names its target by kind, name and namespace.
  - `longhorn-manager.yaml` adds a memory request and no limit to the manager container.
    A kustomize patch is copied verbatim and cannot read a variable, so the values live in the
    patches themselves.
    `tests/longhorn/test_longhorn_control_plane_resources.py::test_each_patched_container_sets_what_upstream_leaves_empty`
    holds which keys each patched container sets, and fails when upstream sets one itself.
  - `longhorn-global-manager.yaml` gives the Deployment v1.13 added a memory request, no
    limit, and two replicas instead of upstream's three. The replicas elect one
    leader, so on two nodes a third adds no failover.
    `tests/longhorn/test_longhorn_control_plane_resources.py::test_the_global_manager_patch_runs_fewer_replicas_than_upstream`
    holds the count above one and below upstream's.
  - `longhorn-ui.yaml`, `longhorn-driver-deployer.yaml` and `longhorn-manager-pre-pull.yaml`
    give requests and limits to the four containers upstream ships with no `resources`:
    longhorn-ui, longhorn-driver-deployer, its `wait-longhorn-manager` init container, and the
    manager DaemonSet's `pre-pull-share-manager-image` sidecar. None of them
    sits in the storage data path, so unlike the manager they take a limit. The sidecar has
    its own file because `longhorn-manager.yaml` names only the manager container.
    `tests/k8s/workloads/test_namespace_resource_defaults.py::test_every_vendored_container_sets_requests_and_limits_or_is_exempt`
    fails a render that leaves an upstream container without a request or a limit and not exempt.
    `longhorn-driver-deployer.yaml` also sets the four `CSI_*_REPLICA_COUNT` variables, which
    the deployer reads to size the four csi-* sidecar Deployments.
    `tests/longhorn/test_longhorn_control_plane_resources.py::test_the_driver_deployer_patch_sets_every_csi_sidecar_replica_count`
    holds three of them to one count, above one and below upstream's three, and
    `csi-snapshotter` to none, because the cluster installs no Kubernetes snapshot type. Raise it
    before you install one.
  - `longhorn-manager-update-strategy.yaml` rolls the manager DaemonSet one pod at a time
    instead of upstream's `maxUnavailable: 100%`. The manager pods serve the
    admission webhook every claim's dry run calls, so one pod keeps serving it through a
    roll. The patch header has why 100% is not load-bearing for an upgrade.
    `tests/longhorn/test_longhorn_control_plane_resources.py::test_the_manager_daemonset_rolls_one_pod_at_a_time`
    fails a render in which the DaemonSet keeps upstream's strategy.
  - `longhorn-storageclass.yaml` replaces the class inside upstream's `longhorn-storageclass`
    ConfigMap, which longhorn-manager reads to create the `longhorn` class. The class omits
    `numberOfReplicas`, because a StorageClass parameter beats the `default-replica-count`
    setting. `tests/longhorn/test_longhorn_storageclass.py::test_the_class_differs_from_upstreams_only_by_the_replica_count`
    holds the class equal to upstream's minus that one parameter, so a release that adds a
    parameter fails until the patch carries it.
  - `longhorn-instance-manager-policy.yaml` adds a rule that names the nodes as the callers of
    the instance manager's iSCSI port, for which upstream ships no rule. It replaces `ingress`
    whole, so
    `tests/longhorn/test_longhorn_instance_manager_policy.py::test_the_patch_is_upstreams_rules_with_the_nodes_named`
    holds it equal to upstream's rules plus `k3s_cni0_gateways`. A third node needs its cni0
    address in both, or no volume attaches there.
  - `longhorn-csi-secret-bind.yaml` and `longhorn-csi-secret-role.yaml` are `$patch: delete`
    patches. They drop upstream's ClusterRoleBinding and ClusterRole that give
    `longhorn-csi-service-account` cluster-wide `get` on every Secret. Upstream needs that
    grant only for a StorageClass with a `csi.storage.k8s.io/*-secret-*` parameter, and no
    class here has one. A class that adds one needs both patches removed first, and
    `tests/longhorn/test_longhorn_csi_secret_grant.py::test_no_longhorn_class_needs_the_dropped_grant`
    fails until they are.
    `tests/longhorn/test_longhorn_csi_secret_grant.py::test_the_patched_render_is_clean`
    fails a render in which the account still reads Secrets cluster-wide. Under
    `prune: false` the live objects stay until the operator deletes them (**operator-only**).
- **The builder writes the Settings, the no-backup class, two NetworkPolicies and one admission
  policy with its binding**
  (`k8s/roles/longhorn/builder.py`; `docs/deploy/homelab-render.md`, *A role's builder*).
  - `settings` writes the ten `Setting` objects, each from one
    `k3s_longhorn_*` key in `defaults/main.yml`. Flux owns each Setting's `value`. longhorn-manager keeps its own
    annotation and status on the object, and the render declares neither, so Flux never takes
    them.
  - `nobackup_class` writes the `longhorn-nobackup` class with
    `kustomize.toolkit.fluxcd.io/force: enabled`, so Flux deletes and recreates the class when
    an immutable parameter changes.
  - `metrics_policy` writes the policy that admits Prometheus to
    the manager's metrics port.
  - `ui_policy` writes the policy that admits Traefik to the UI, and nothing else.
  - `instance_manager_tolerations` writes the admission policy of the next section.
  - `longhorn_images` writes the admission policy that holds every EngineImage and every
    `*-image` Setting to `docker.io/longhornio/`
    (`tests/longhorn/test_longhorn_write_policies.py::test_longhorn_takes_no_other_image`).
    A release that publishes under another prefix fails
    `tests/longhorn/test_longhorn_write_policies.py::test_longhorn_takes_every_image_its_manifest_names`,
    so change `IMAGE_PREFIX` in the same PR as the bump. To remove the policy, land the
    revert, then the operator deletes the binding and the policy (**operator-only**):
    `sudo k3s kubectl delete validatingadmissionpolicybinding,validatingadmissionpolicy longhorn-images`.
- **A DataEngineSpecific Setting's value is a JSON map serialised as a string.**
  `default-replica-count` and both `snapshot-data-integrity` Settings render
  `{"v1":"...","v2":"..."}` in the compact form the manager stores, so the render equals the
  live value.
  `tests/longhorn/test_snapshot_data_integrity_patch_is_a_json_map.py::test_a_rendered_setting_carries_its_default_as_a_json_map_string`
  holds the shape of all three Settings, and
  `tests/longhorn/test_snapshot_data_integrity_patch_is_a_json_map.py::test_a_bare_string_value_is_flagged`
  is its red half.
- **The CSI components' memory requests are a Setting, not a patch**.
  `system-managed-csi-components-resource-limits` carries
  `k8s/roles/longhorn/defaults/main.yml:k3s_longhorn_csi_sidecar_memory_request` for
  `csi-attacher`, `csi-provisioner`, `csi-resizer` and `csi-snapshotter`,
  `k8s/roles/longhorn/defaults/main.yml:k3s_longhorn_csi_plugin_memory_request` for the
  `longhorn-csi-plugin` container, and
  `k8s/roles/longhorn/defaults/main.yml:k3s_longhorn_csi_node_sidecar_memory_request` for
  `node-driver-registrar` and `longhorn-liveness-probe`. The driver deployer creates those
  objects at runtime, so no patch can reach them. longhorn-manager treats the Setting as the
  only source of those containers' `resources` and clears anything else hourly, so a second
  writer makes each object roll on every tick. Each entry is a `requests` block alone.
  Changing a plugin value rolls the plugin DaemonSet one pod at a time, and RWX shares stay
  mounted through it; the comment above the plugin key has the evidence.
  `tests/longhorn/test_longhorn_control_plane_resources.py::test_the_csi_setting_requests_the_defaults_values_for_every_csi_component`
  holds the shape.
- **Two kinds of Longhorn pod stay BestEffort, because Longhorn offers no knob for them.**
  longhorn-manager builds the engine-image DaemonSet with no `resources` and no setting that
  sets them.
  `k8s/roles/longhorn/defaults/main.yml:DECIDED: accept BestEffort for the engine-image pods`
  says why a second writer is worse than an evicted pod its DaemonSet recreates. A LimitRange
  in `longhorn-system` would also give the instance-managers default limits, which can OOM-kill
  them. The backup and trim Job pods are short-lived, and the RecurringJob
  controller builds their CronJobs with no `resources` either.
- **The v1 instance-manager has a CPU request and no memory request**. longhorn-manager
  builds its pod with only the CPU requirement, and no Setting, annotation or CR field carries
  memory. An admission mutation could add one but is rejected. The `DECIDED:` marker beside
  `k3s_longhorn_csi_sidecar_memory_request` in `defaults/main.yml` has the reasons. That ruling
  covers `resources` alone, and the mutation in the next section touches no resource.

## An instance-manager pod has no time limit on a lost node, and the operator deletes the policy

- **`k8s/roles/longhorn/builder.py:instance_manager_tolerations` keeps the pod on a node that goes
  away.** Kubernetes gives every pod 300 s on an unreachable node and then queues its deletion.
  The kubelet carries that out when the node returns, and the volumes the pod serves abort while
  in use. The policy removes `tolerationSeconds` from the pod's `not-ready` and `unreachable`
  tolerations at creation.
  `tests/longhorn/test_longhorn_instance_manager_tolerations.py::test_any_other_toleration_is_left_alone`
  holds it to those two.
- **A pod picks the policy up only when it is created.** Never restart or delete an
  instance-manager pod to apply a change here, because that cuts off every volume it serves. The
  weekly restart recreates both.
- **The application pods still leave a lost node after their own 300 s.** The policy keeps the
  engine alive for their unmount and nothing more.
- **No pre-merge check compiles the expression.** The role's tests evaluate only the predicate.
  A CEL error fails the Flux apply of this forward-only tag, so run a changed expression against
  a throwaway `kube-apiserver` of the cluster's version first.
- **`failurePolicy: Ignore` covers a failing expression, not every refusal.** In Kubernetes 1.37
  an API server that has not loaded its OpenAPI schema yet can answer the create with a 503.
  longhorn-manager retries the create after a backoff.
- **Longhorn's `taint-toleration` setting is no substitute.** Longhorn documents it as not for
  `kubernetes.io` keys, and it would also hold the CSI sidecar Deployments' pods on the
  dead node.
- **While the node is away its volumes read `unknown`, not `faulted`.** `LonghornVolumeDegraded`
  excludes `unknown`, so `K8sNodeNotReady` is the alert for the outage.
- **To remove the policy, land the revert before the delete**, or Flux applies it again. The tag
  renders `prune: false`, so once the revert has promoted the operator deletes the binding and
  then the policy (**operator-only**):
  `sudo k3s kubectl delete mutatingadmissionpolicybinding,mutatingadmissionpolicy longhorn-instance-manager-tolerations`.
  A running pod keeps its unlimited tolerations until it is recreated.

## Host tasks and the backup plane

Two host components install Longhorn's host half on each node: `k3s-server`
(`hosts/components/k3s-server/component.yml`) on daniel-box and `k3s-agent`
(`hosts/components/k3s-agent/component.yml`) on daniel-server. Each installs the `open-iscsi`,
`nfs-common` and `multipath-tools` packages and the multipathd drop-in
`/etc/multipath/conf.d/50-homelab-longhorn.conf`. No host file writes a
Longhorn object that Flux owns: this role owns the Settings and classes, the CSI sidecar
requests among them, `longhorn-reconcile` the labels, and `longhorn-backup` the
credentials, the backup targets and the RecurringJobs. No file under /etc/rancher/k3s stages
these manifests or the CoreDNS, MetalLB and RBAC ones, so no file remains for a hand `kubectl apply -f` to write a Flux-owned object from.
The first bring-up run skips only `kubeconfig`. `docs/deploy/flux-deploy-plane.md`, *Bootstrapping Flux on a
rebuilt cluster*, has the steps.
