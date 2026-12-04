# cluster-base — the PriorityClasses and the read-only cluster identity

The four workload-tier PriorityClasses (`k8s/roles/cluster-base/templates/priorityclass.yaml.j2`),
and the `homelab-readonly` ServiceAccount
(`k8s/roles/cluster-base/defaults/main.yml:cluster_base_readonly_sa_name`) with its
ClusterRole, bindings and token Secret (`k8s/roles/cluster-base/templates/readonly-rbac.yaml.j2`).
Two objects here are needed before Flux can run. Flux's
own controllers name `homelab-critical`
(`tests/k8s/flux/test_flux_priority_classes_come_from_cluster_base.py::test_every_flux_priority_class_is_built_in_or_rendered_here`),
and the read-only kubeconfig
(`hosts/components/k3s-server/templates/k3s-readonly-kubeconfig.j2`) carries the token this
Secret holds.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=cluster-base` gates the rollout
- **Route:** none (no `templates/ingressroute.yaml.j2`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml`
  from its first commit. A rebuilt cluster applies it by hand before it installs Flux, as step 2 of
  `docs/recovery/longhorn-disaster-recovery.md`'s *Procedure (fresh host, total loss)*.
- **The tag renders `prune: false`** (`flux_prune: false`, with the `DECIDED:` marker beside it
  in `defaults/main.yml`). A render that drops a PriorityClass or the identity leaves it serving.
  The cost: an object removed from the render stays live until the operator deletes it
  (**operator-only**).
- **`NEVER_SHED` names the tag** in `scripts/renderer/template_filters/service_tier.py`. The role is
  untiered and renders no workload, so the lost-node break-glass has nothing to scale. The
  entry stays in the set because
  `tests/k8s/workloads/test_shed_set_is_derived_from_tier.py::test_never_shed_matches_the_untiered_roles_that_never_prune`
  holds the set equal to the untiered roles that set `flux_prune: false`.
- **The identity's name and namespace are a mirrored pair.** `hosts/components/k3s-server/defaults/main.yml`
  keeps `k3s_readonly_sa_name` and `k3s_readonly_sa_namespace` for the kubeconfig and the audit
  policy, and this role's template reads `cluster_base_readonly_sa_name` and
  `cluster_base_readonly_sa_namespace`.
  `tests/k8s/flux/test_cluster_base_mirrors_the_k3s_identity.py::test_each_mirrored_pair_is_equal`
  holds each pair equal, so a rename changes both sides in one PR.
- **`templates/dryrun-rbac.yaml.j2` renders the pre-merge dry-run identity**, `homelab-dryrun`.
  Its ClusterRole grants `create` and `patch` on `cluster_base_dryrun_resources`, and its
  ValidatingAdmissionPolicy denies it every request that is not a dry run and every request on
  a Secret. `scripts/validate/cluster_dry_run.py` runs as it. The ClusterRole also grants
  `create` alone on a ValidatingAdmissionPolicy, so the dry run can make the API server compile
  each policy's CEL. The identity's own admission policy does not guard this grant, because the
  API server exempts writes to admission policies from every API-defined policy. The marker
  `k8s/roles/cluster-base/templates/dryrun-rbac.yaml.j2:DECIDED: the identity may` says why the
  grant is safe. The `every-admission-binding-names-a-rendered-policy` row of
  `tests/k8s/rendered_properties/_security_property_rows.py` fails a render with a
  ValidatingAdmissionPolicyBinding whose policy the render lacks, so a created policy cannot
  fill a waiting binding. A kind the render starts applying needs its
  resource in `cluster_base_dryrun_resources`:
  `tests/k8s/rbac/test_dryrun_identity.py::test_every_kind_the_dry_run_applies_is_granted`
  fails until it is there. `docs/claude/sessions/claude-agent-user.md`, *A pre-merge dry run*,
  has the operator's setup.
- **`k3s_readonly_crd_api_groups` lives in this role's defaults.** It keeps its `k3s_` name
  because the key's readers are in this role alone. `headlamp_k8s_crd_api_groups` mirrors it.
- **`templates/skip-probe-configmap.yaml.j2` is inert on purpose.** It proves that
  `kustomize.toolkit.fluxcd.io/reconcile=disabled` makes kustomize-controller skip an object,
  which the break-glass procedures of `docs/recovery/break-glass.md` rely on. The operator annotates it
  in the cluster, edits `data.value`, and reads the value survive two reconciles (**operator-only**).
- **Every `priorityClassName` in the `flux` render names a class this role renders**, or a
  Kubernetes built-in.
  `tests/k8s/flux/test_flux_priority_classes_come_from_cluster_base.py::test_every_flux_priority_class_is_built_in_or_rendered_here`
  holds that, because the hand apply of step 2 is what lets Flux's pods admit.
- **The role's templates carry the `DECIDED:` markers** about `globalDefault` and
  PodDisruptionBudgets; they moved here with `templates/priorityclass.yaml.j2` from the k3s setup role, since deleted.
