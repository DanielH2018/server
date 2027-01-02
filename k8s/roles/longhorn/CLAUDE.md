# longhorn — the storage control plane and the `longhorn` StorageClass

Longhorn's manager DaemonSet, its CRDs, its admission webhook and driver deployer
(`k8s/roles/longhorn/files/upstream/longhorn.yaml`), and the ConfigMap that tells the manager
which `longhorn` StorageClass to create (`k8s/roles/longhorn/files/patches/longhorn-storageclass.yaml`).
Every PVC in the cluster but `media-data` binds through it; that one claim binds a static PV of
the `media-local` class (`k8s/roles/media-volume/defaults/main.yml:media_volume_storage_class`).
A bad apply here detaches volumes under every stateful service while host probes stay green.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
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
  its kind
  (`scripts/renderer/tests/bundle/test_renderer_crd_census.py::test_no_render_target_renders_a_crd_under_prune`).
  The cost: an object removed from the render, or retired by a later release, stays live until the
  operator deletes it (**operator-only**).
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
- **Each patch's header has its reason.** One test holds the resource values the patches set
  (`tests/longhorn/test_longhorn_control_plane_resources.py::test_each_patched_container_sets_what_upstream_leaves_empty`).
- **A StorageClass with a secret parameter needs both `longhorn-csi-secret` patches removed first**
  (`tests/longhorn/test_longhorn_csi_secret_grant.py::test_no_longhorn_class_needs_the_dropped_grant`).
- **A third node needs its cni0 address in both `k3s_cni0_gateways` and
  `longhorn-instance-manager-policy.yaml`,** or no volume attaches there.
- **A release that publishes its images under another prefix needs `IMAGE_PREFIX` in the same PR as
  the bump** (`tests/longhorn/test_longhorn_write_policies.py::test_longhorn_takes_every_image_its_manifest_names`).
  To remove the `longhorn-images` policy, land the revert, then the operator deletes the binding and
  the policy (**operator-only**):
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

## Longhorn may detach a volume early only from a node that is down

- **`k8s/roles/longhorn/builder.py:detach_after_unmount` refuses Longhorn's delete of a
  VolumeAttachment while the attachment's node is Ready.** longhorn-manager takes the end of any pod
  shutdown for a forced delete, and detaches a volume the node may still be unmounting
  ([upstream's issue](https://github.com/longhorn/longhorn/issues/14838)). After a refusal,
  Kubernetes detaches the volume once the node has unmounted it.
- **A node that is not Ready, has the out-of-service taint or is deleted is still detached at once**
  (`tests/longhorn/test_longhorn_detach_after_unmount.py::test_a_node_that_cannot_unmount_is_detached`).
  So the force-delete step for a dead daniel-server in `docs/recovery/break-glass.md` keeps its speed.
- **A refusal is an error line from longhorn-manager that names `longhorn-detach-after-unmount`.** It
  retries a few times, then drops the pod, and nothing needs doing.
- **One gap stays.** A node that was cut off from the network can return while the API server still
  holds it as not Ready, and Longhorn can then detach early.
- **Remove the policy once the running Longhorn checks the node itself.** The change is upstream's
  [pull request 5305](https://github.com/longhorn/longhorn-manager/pull/5305). Land the revert after
  that upgrade is verified, never in the same PR. The tag renders `prune: false`, so the operator
  then deletes the binding and the policy (**operator-only**):
  `sudo k3s kubectl delete validatingadmissionpolicybinding,validatingadmissionpolicy longhorn-detach-after-unmount`.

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

One host component installs Longhorn's host half on each node: `k3s-node`
(`hosts/components/k3s-node/component.yml`). It installs the `open-iscsi`,
`nfs-common` and `multipath-tools` packages and the multipathd drop-in
`/etc/multipath/conf.d/50-homelab-longhorn.conf`. No host file writes a
Longhorn object that Flux owns: this role owns the Settings and classes, the CSI sidecar
requests among them, `longhorn-reconcile` the labels, and `longhorn-backup` the
credentials, the backup targets and the RecurringJobs. No file under /etc/rancher/k3s stages
these manifests or the CoreDNS, MetalLB and RBAC ones, so no file remains for a hand `kubectl apply -f` to write a Flux-owned object from.
The first bring-up run skips only `kubeconfig`. `docs/deploy/flux-deploy-plane.md`, *Bootstrapping Flux on a
rebuilt cluster*, has the steps.
