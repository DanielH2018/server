# failed-pod-reaper — deletes the finished pods a reboot leaves beside their replacements

Two CronJobs run `k8s/roles/failed-pod-reaper/files/failed_pod_reaper.py` every 15 minutes.
`failed-pod-reaper` reaps the workload namespace, and `failed-pod-reaper-addons` reaps every other
namespace that runs a ReplicaSet. See repo-root `CLAUDE.md` for shared conventions.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=failed-pod-reaper` gates the rollout
- **Image:** `python` (`failed_pod_reaper_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml`. Each revision
  runs both CronJobs once as gate Jobs (`flux_cronjob_gates`), which fail the revision on a
  list or a delete that errors.

## Notable

- **The CronJobs delete the ReplicaSet pods a reboot or a k3s restart leaves Failed or
  Succeeded**. Two kubelet paths make one, and nothing else deletes it, because the
  controller-manager's `terminated-pod-gc-threshold` is 12500 pods. Kubelet's graceful node
  shutdown (`hosts/components/k3s-server/`) stops every running pod before a reboot and gives
  it a `DisruptionTarget` condition with reason `TerminationByKubelet`. A pod whose containers
  exit 0 ends `Succeeded` with no reason, and one whose containers exit non-zero ends `Failed`
  with reason `Terminated`. Most end `Succeeded`: on 2026-11-29 the cluster held 127 of those
  and 34 Failed ones. Every weekly reboot leaves one beside each replacement, in every
  namespace that runs a ReplicaSet. A pod it admits during that shutdown ends `Failed` with
  reason `NodeShutdown` instead. And the kubelet can admit a GPU pod before dri-device-plugin
  re-registers, which ends it `Failed` with `UnexpectedAdmissionError`. Every 15 minutes the
  jobs delete each `Succeeded` pod a ReplicaSet owns that carries the `TerminationByKubelet`
  condition, and each `Failed` one whose reason is `Terminated`, `NodeShutdown`,
  `UnexpectedAdmissionError` or `OutOf<resource>`; an `Evicted` pod stays as evidence of
  pressure. The rule is `k8s/roles/failed-pod-reaper/files/failed_pod_reaper.py:is_tombstone`.
  `K8sFailedPodNotReaped` (`k8s/roles/observability/files/rules/k8s-workloads.yaml`) warns
  when a Failed or Succeeded ReplicaSet pod outlives an hour, which names a namespace no list
  covers, a tombstone shape the rule misses, or a reaper that stopped.
  `failed-pod-reaper` reaps the workload namespace. It runs
  in `homelab`, not `kube-system`, because a Role grants only in its own namespace. Its Role
  grants `list` and `delete` on every pod there: RBAC cannot name pods it has not seen.
  Lowering the GC threshold instead was rejected, because PodGC also deletes the Job pods
  whose logs the health readers read.
- **The `failed-pod-reaper-addons` CronJob reaps every other namespace that runs a ReplicaSet, and
  deletes every Failed Job pod in `kube-system` and `longhorn-system`**. It runs the
  same script from `kube-system`. `failed_pod_reaper_tombstone_namespaces` lists the
  namespaces it reaps for tombstones only, and
  `tests/k8s/flux/test_failed_pods_outside_homelab_have_a_cleanup.py::test_every_namespace_that_runs_a_replicaset_has_a_tombstone_reaper`
  fails a namespace with a Deployment that no list names.
  Those namespaces run Jobs this repo does not render, k3s's helm-install Jobs and Longhorn's
  backup Jobs, so no `ttlSecondsAfterFinished` ages a run the reboot interrupts. The Job object
  keeps the failure on record and Loki keeps the output; the rule is
  `k8s/roles/failed-pod-reaper/files/failed_pod_reaper.py:is_failed_job_pod`.
  `homelab` keeps its Job pods, because the health readers read their logs. The rule also
  takes the failed pods of the one rendered CronJob in those namespaces, `longhorn-reconcile`;
  its `failedJobsHistoryLimit` keeps the failed Jobs, and Loki keeps their output. Each listed
  namespace in either list gets a Role and a RoleBinding to the
  `failed-pod-reaper-addons` ServiceAccount in `kube-system`. That grant reaches every pod in those
  namespaces, so it has its own account in `kube-system`: a pod in `homelab` cannot run as it,
  and the `homelab` reaper's account holds no grant outside `homelab`. `system-upgrade` is not
  listed: the SUC controller's `SYSTEM_UPGRADE_JOB_TTL_SECONDS_AFTER_FINISH` of 900 ages its
  Plan Jobs out.
- **The reapers are a role of their own, not part of dri-device-plugin.**
  The graceful-shutdown tombstones in every namespace and the add-on Job pods are a larger job
  than the GPU admission rejects alone.

## What it writes (the autonomous-role contract)

Both CronJobs run every 15 minutes (`*/15 * * * *`, `concurrencyPolicy: Forbid`) and once
per role revision as gate Jobs. They change state with no human in the loop, so their
authority is written here to keep a later edit from widening it.

- **Deletes, and nothing else.** One `DELETE` per pod the rules above select, each with a
  `uid` precondition, in the namespaces `REAPER_NAMESPACES` and `REAPER_JOB_NAMESPACES` name.
  `tests/k8s/rbac/test_rbac_against_rest_script.py` holds each Role to the calls the script
  makes.
- **Never** a pod that is Running, Pending or Unknown, a `Succeeded` pod without the node
  shutdown's `TerminationByKubelet` condition, a `Succeeded` Job pod, an `Evicted` pod, a pod a
  DaemonSet or a StatefulSet owns, or a Job pod in `homelab`.
- **Reverse:** a deleted tombstone has a running replacement, and its output is in Loki. There
  is nothing to restore.

## Editing

- Manifests: `k8s/roles/failed-pod-reaper/builder.py`. `reaper` writes both CronJobs and their
  ConfigMaps into `cronjob.yaml`, and `_grant` writes each Role and RoleBinding of `rbac.yaml`.
