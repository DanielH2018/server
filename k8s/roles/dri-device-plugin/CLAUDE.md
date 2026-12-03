# dri-device-plugin — advertises the AMD render node as a schedulable resource

A `generic-device-plugin` DaemonSet that advertises `/dev/dri/renderD128` to the kubelet as
the extended resource `devic.es/dri`, so jellyfin and tdarr can request GPU transcoding
without either pod running privileged
(`tests/services/media/test_dri_resource_name_agrees.py::test_the_plugin_advertises_the_name_the_consumers_request`). See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=dri-device-plugin` gates the rollout
- **Image:** `ghcr.io/squat/generic-device-plugin` (`dri_device_plugin_k8s_image`)
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Digest-pinned image** — validated against the exact VAAPI encode path it advertises.
- **Namespace: `kube-system`, not the workload namespace.** An extended resource is a node
  property, so every namespace's pods can request it once advertised there.
- **A DaemonSet**, one pod per node.
- **Flux applies it.** Its `containers_list` entry is
  in `k8s/services.yml`, so nothing applies it by hand. A merged change
  reaches the cluster when `promote` publishes and verifies the next bundle.
- **The verify is an alert, not a Job.** The soak reads `K8sExtendedResourceMissing`
  (`verify="true"` in `k8s/roles/observability/files/rules/k8s-workloads.yaml`), which
  fires when no node reports allocatable `devic.es/dri` above 0. It replaces the rollout wait and
  the `devic.es/dri` readback. A running DaemonSet is not the property that
  matters: the plugin can be healthy while jellyfin and tdarr sit Pending for a resource nothing
  offers, and the alert reads that resource.

## Notable

- **The one privileged workload in the media stack**, on purpose: it needs privilege to
  register the gRPC socket and hand out device file descriptors, so none of the nine media
  workloads that consume `devic.es/dri` has to be.
- `dri_device_plugin_count: 4` is a scheduling allowance, not a hardware fact — it's one
  physical render node, multiplexed across however many pods request it concurrently.
- `priorityClassName: system-node-critical` — this must not be the pod evicted to make room
  for jellyfin or tdarr, which is exactly backwards from what losing it does to them.
- **A k3s restart without a reboot leaves the same gap as a reboot** (#9239). The kubelet runs
  inside the k3s process, and every kubelet start empties `/var/lib/kubelet/device-plugins`,
  which deletes this plugin's socket. The plugin logs `failed to stat plugin socket ... no such
  file or directory`, waits 5 seconds and registers again. Until it registers, the kubelet holds
  no healthy `devic.es/dri` device and rejects a GPU pod with `UnexpectedAdmissionError`. The
  plugin pod does not restart, so its age and restart count hide the gap; its log shows it. On
  2026-11-18 k3s on daniel-box exited three times between 21:20 and 21:26 UTC, each after
  kube-controller-manager logged `leaderelection lost` (#9060), and the tdarr ReplicaSet
  created three pods before one ran.
- **A GPU pod the kubelet rejects in that gap stays `Failed` until the `failed-pod-reaper`
  role deletes it.** `k8s/roles/failed-pod-reaper/CLAUDE.md` has the rule, and the tombstones
  the weekly reboot leaves in every namespace.

## Editing

- Manifest: `k8s/roles/dri-device-plugin/templates/daemonset.yaml.j2`.
