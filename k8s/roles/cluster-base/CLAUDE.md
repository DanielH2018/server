# cluster-base — the PriorityClasses and the read-only cluster identity

The four workload-tier PriorityClasses (`k8s/roles/cluster-base/builder.py:priority_classes`),
and the `homelab-readonly` ServiceAccount
(`estate/vars.yml:k3s_readonly_sa_name`) with its
ClusterRole, bindings and token Secret (`k8s/roles/cluster-base/builder.py:readonly_rbac`).
Two objects here are needed before Flux can run. Flux's
own controllers name `homelab-critical`
(`tests/k8s/flux/test_flux_priority_classes_come_from_cluster_base.py::test_every_flux_priority_class_is_built_in_or_rendered_here`),
and the read-only kubeconfig
(`hosts/components/k3s-server/templates/k3s-readonly-kubeconfig.j2`) carries the token this
Secret holds.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=cluster-base` gates the rollout
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- A rebuilt cluster applies it by hand before it installs Flux, as step 2 of
  `docs/recovery/longhorn-disaster-recovery.md`'s *Procedure (fresh host, total loss)*.
- **The tag renders `prune: false`** (`flux_prune: false`, with the `DECIDED:` marker beside it
  in `defaults/main.yml`). A render that drops a PriorityClass or the identity leaves it serving.
  The cost: an object removed from the render stays live until the operator deletes it
  (**operator-only**). `tests/k8s/flux/test_plumbing_tags_never_prune.py::test_a_plumbing_tag_is_never_pruned`
  holds the flag.
- **A rename of the identity also changes daniel-box's package.** Its kubeconfig and audit
  policy (`hosts/components/k3s-server/`) read the same two keys, and a changed audit policy
  takes a k3s restart.
- **`k3s_readonly_crd_api_groups` lives in this role's defaults.** It keeps its `k3s_` name
  because the key's readers are in this role alone. `headlamp_k8s_crd_api_groups` mirrors it.
- **Every `priorityClassName` in the `flux` render names a class this role renders**, or a
  Kubernetes built-in.
  `tests/k8s/flux/test_flux_priority_classes_come_from_cluster_base.py::test_every_flux_priority_class_is_built_in_or_rendered_here`
  holds that, because the hand apply of step 2 is what lets Flux's pods admit.
- **The role's builder carries the `DECIDED:` markers** about `globalDefault` and
  PodDisruptionBudgets, in `builder.py:priority_classes`.
