# dri-device-plugin — advertises the AMD render node as a schedulable resource

A `generic-device-plugin` DaemonSet that advertises `/dev/dri/renderD128` to the kubelet as
the extended resource `devic.es/dri`, so jellyfin and tdarr can request GPU transcoding
without either pod running privileged
(`tests/services/media/test_dri_resource_name_agrees.py::test_the_plugin_advertises_the_name_the_consumers_request`). See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=dri-device-plugin` gates the rollout
- **Images:** `ghcr.io/squat/generic-device-plugin` (`dri_device_plugin_k8s_image`), `python`
  (`dri_device_plugin_reaper_image`)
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
- **The reaper CronJobs delete the ReplicaSet pods a reboot or a k3s restart leaves Failed**
  (#6367). Two kubelet paths make one, and nothing else deletes it, because the
  controller-manager's `terminated-pod-gc-threshold` is 12500 pods. Kubelet's graceful node
  shutdown (`hosts/components/k3s-server/`) stops every running pod before a reboot and marks it
  `Failed` with reason `Terminated`, so every weekly reboot leaves one beside each replacement,
  in every namespace that runs a ReplicaSet. And the kubelet can admit a GPU pod before this
  plugin re-registers, which ends it `Failed` with `UnexpectedAdmissionError`. Every 15
  minutes the jobs delete each `Failed` pod a ReplicaSet owns whose reason is `Terminated`,
  `UnexpectedAdmissionError` or `OutOf<resource>`; an `Evicted` pod stays as evidence of
  pressure. The rule is `k8s/roles/dri-device-plugin/files/dri_admission_reaper.py:is_tombstone`.
  `K8sFailedPodNotReaped` (`k8s/roles/observability/files/rules/k8s-workloads.yaml`) warns
  when one outlives an hour, which names a namespace no list covers or a reaper that stopped.
  `dri-admission-reaper` reaps the workload namespace. It runs
  in `homelab`, not `kube-system`, because a Role grants only in its own namespace. Its Role
  grants `list` and `delete` on every pod there: RBAC cannot name pods it has not seen.
  Lowering the GC threshold instead was rejected, because PodGC also deletes the Job pods
  whose logs the health readers read.
- **The `addon-job-reaper` CronJob reaps every other namespace that runs a ReplicaSet, and
  deletes every Failed Job pod in `kube-system` and `longhorn-system`** (#6460). It runs the
  same script from `kube-system`. `dri_device_plugin_reaper_tombstone_namespaces` lists the
  namespaces it reaps for tombstones only, and
  `tests/k8s/flux/test_failed_pods_outside_homelab_have_a_cleanup.py::test_every_namespace_that_runs_a_replicaset_has_a_tombstone_reaper`
  fails a namespace with a Deployment that no list names.
  Those namespaces run Jobs this repo does not render, k3s's helm-install Jobs and Longhorn's
  backup Jobs, so no `ttlSecondsAfterFinished` ages a run the reboot interrupts. The Job object
  keeps the failure on record and Loki keeps the output; the rule is
  `k8s/roles/dri-device-plugin/files/dri_admission_reaper.py:is_failed_job_pod`.
  `homelab` keeps its Job pods, because the health readers read their logs. The rule also
  takes the failed pods of the one rendered CronJob in those namespaces, `longhorn-reconcile`;
  its `failedJobsHistoryLimit` keeps the failed Jobs, and Loki keeps their output. Each listed
  namespace in either list gets a Role and a RoleBinding to the
  `addon-job-reaper` ServiceAccount in `kube-system`. That grant reaches every pod in those
  namespaces, so it has its own account in `kube-system`: a pod in `homelab` cannot run as it,
  and the `homelab` reaper's account holds no grant outside `homelab`. `system-upgrade` is not listed: the SUC controller's
  `SYSTEM_UPGRADE_JOB_TTL_SECONDS_AFTER_FINISH` of 900 ages its Plan Jobs out. The sweep stays
  in this role rather than a role of its own because it runs the same script; a second role
  would add a `containers_list` entry and an image pin for one more predicate.

## Editing

- Manifests: `k8s/roles/dri-device-plugin/templates/daemonset.yaml.j2`, and the reaper's
  `k8s/roles/dri-device-plugin/templates/admission-reaper-cronjob.yaml.j2` and
  `k8s/roles/dri-device-plugin/templates/admission-reaper-rbac.yaml.j2`.
