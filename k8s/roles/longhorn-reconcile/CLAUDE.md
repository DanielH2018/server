# longhorn-reconcile — the hourly job that holds each volume in its backup tier

A CronJob in `longhorn-system` that labels Longhorn Volume CRs with the recurring-job group
their tier names and sets each Volume's backup target
(`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:plan`). It is the only writer of
those labels. A patch that moves a volume into another tier also stamps the time it moved, which
`longhorn-backup-health` reads. The job also holds a snapshot limit on the volume of each listed
claim.

It does not touch the CSI sidecar Deployments
(`k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_render.py::test_the_role_grants_nothing_on_deployments`).
Their memory request is the `longhorn` role's `system-managed-csi-components-resource-limits`
Setting (`k8s/roles/longhorn/defaults/main.yml:k3s_longhorn_csi_sidecar_memory_request`), which
longhorn-manager enforces. The manager clears any other value on its hourly tick, so a patch
from this job rolls each of the four Deployments about twice an hour. Do not add a
Deployment write here.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-reconcile` gates the
  rollout
- **Image:** `python` (`k8s_python_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## Don't write Deployments from this job, don't delete the role, and never change a group label by a byte

- **A second writer to the CSI sidecars' `resources` restarts the flip-flop.** The test
  named in the opening paragraph keeps this job off the four containers.
- **Deleting the role deletes the CronJob.** The tag takes the default deletion policy, so the
  CronJob goes with the Kustomization, and nothing else writes the labels.
- **The group names are a contract with the RecurringJobs.** A one-byte change in a label drops
  a volume out of its job with nothing failing. The script imports them from
  `scripts/lib/longhorn_lib/longhorn_backups.py`, as the backup readers do, and
  `k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile.py::test_the_group_labels_are_the_live_ones`
  types them out.

## What it writes, and how often (the autonomous-role contract)

The job runs hourly (`17 * * * *`, `concurrencyPolicy: Forbid`) and once per role revision as a
gate Job in `longhorn-reconcile-verify`. It changes state with no human in the loop, so its
authority is written here to keep a later edit from widening it.

- **Writes, and nothing else.**
  - A JSON merge patch of `spec.snapshotMaxSize` on the volume bound to a claim in
    `k8s/roles/longhorn-reconcile/defaults/main.yml:longhorn_reconcile_k8s_snapshot_limit_claims`,
    set to twice the volume's `spec.size`
    (`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:hold_snapshot_limits`). It is a
    patch of its own, sent after every tier patch, so a limit Longhorn refuses blocks no tier
    change and still fails the run
    (`tests/test_longhorn_reconcile_limit.py::test_a_refused_limit_blocks_no_tier_change_and_fails_the_run`).
    No other volume's limit is written, and a claim with no bound volume gets none
    (`tests/test_longhorn_reconcile_limit.py::test_only_the_volume_bound_to_a_listed_claim_takes_twice_its_size`).
    The operator ruled on 2026-12-29 that this job sets the limit, so that a Job, its account and
    its grants could go.
  - A JSON merge patch on a `volumes.longhorn.io` object for its tier. It touches only the label keys
    `recurring-job-group.longhorn.io/{default, no-backup, weekly-backup-d0..d6}`,
    `spec.backupTargetName` and the annotation below. One tier patch per volume that must move,
    labels, target and annotation together.
  - The same patch carries the per-job label `recurring-job.longhorn.io/trim`. The
    script never writes a `recurring-job-group.longhorn.io/trim` key.
  - A patch that moves a volume into another tier, a different set of group labels or
    another backup target, also sets the annotation `homelab/tier-since` to the run's
    time (`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:tier_of`).
    `longhorn-backup-health` anchors the volume's first-run grace to it. The trim arm's
    explicit `default` on an unlabelled volume is no move and stamps nothing.
- **The trim arm labels an attached volume that a ReplicaSet or StatefulSet runs.** The volume's
  `status.state` is `attached` and `status.kubernetesStatus.workloadsStatus` holds a
  `Running` ReplicaSet or StatefulSet. The arm removes the label when either stops holding, so
  a claim only a CronJob mounts never joins and the `trim` RecurringJob
  attaches no idle volume. A volume that gains the label and sits in the daily tier also gets
  `recurring-job-group.longhorn.io/default`, because Longhorn adds `default` only to a volume
  with no job of its own. It never sets `default` on a `no-backup` or weekly-shard volume.
  The rule lags by up to an hour, because the job runs hourly.
- **The trim arm covers every volume the rule admits.** No list bounds it. Every run
  prints `trim would-admit: <claims>`, the claims the rule admits, which are the claims the arm
  labels. The arm calls only `list` and `patch` on volumes, so the grants below are unchanged.
  `tests/test_longhorn_reconcile_trim.py::test_a_second_run_with_the_trim_arm_changes_nothing`
  holds the unbounded set.
- **A converged cluster gets no write.** The run reads the Volume list and the PVC list, plans,
  and patches only what differs. `tests/test_longhorn_reconcile.py::test_a_second_run_changes_nothing`
  proves it, and the gate Job's `homelab/rerun-safe` names that test.
- **The target arm moves two cases and nothing else.** A volume whose claim is on the `r2`
  list and whose target is not `r2` moves to `r2`. A volume on `r2` whose claim is on no list
  returns to `default`, the B2 target. Any other volume keeps its target, a blank one included:
  normalising a blank target to `default` would patch every volume on the first run.
  `tests/test_longhorn_reconcile.py::test_each_target_transition_writes_the_live_target_name`
  holds the table.

## Report-only first; RBAC stays at list and patch; a volume on two lists or in no group is never guessed at

- **Report-only first.** `longhorn_reconcile.py --report-only` makes the same two reads and
  prints `would patch ...` lines with no write. Run it with a read-only credential before a
  change to the script or to a tier list; on a converged cluster it prints no `would patch`
  line.
- **RBAC is the verbs the script calls. The target arm and the snapshot limit add none.**
  `list` and `patch` on
  `volumes.longhorn.io`, and a ClusterRole with `list` on `persistentvolumeclaims`. No grant
  reaches a Deployment. `get` on volumes is absent because the script lists once and never
  reads a single volume. ENFORCED:
  `tests/k8s/rbac/test_rbac_against_rest_script.py::test_the_longhorn_reconcile_role_grants_every_call_its_script_makes`.
- **An admission policy keeps a Volume's owner references out of the job's reach.**
  `k8s/roles/longhorn-reconcile/builder.py:admission_policy` covers this job, which may patch
  every Volume. Another job that gains that verb needs its account there:
  `tests/longhorn/test_longhorn_write_policies.py::test_no_job_that_may_patch_a_volume_can_give_it_an_owner`.
- **A failed read writes nothing.** Both lists are read before the first patch. A refused patch
  fails the run (exit 1); the next hourly run retries.
- **A claim on both the weekly and the no-backup list stops the run before any write.** The
  Such a volume would carry both labels, which nothing intends.
- **An unlisted volume in no group stays in none.** Every step moves a volume out of a group it
  carries. Longhorn holds a volume with no group label in `default`, so a claim on the weekly or
  the no-backup list leaves that implicit `default` for its shard or `no-backup`.
  `tests/test_longhorn_reconcile.py` holds the first with its `no-group` row, and the
  no-backup and weekly properties of `tests/test_longhorn_reconcile_labels.py` hold the second.
- **Scope of the way out of `no-backup`.** A `no-backup` volume leaves it only when its PVC is
  `longhorn`-class and off the no-backup list: for its shard when the claim is on the weekly
  list, else for `default`. Most no-backup volumes were never on a list: `longhorn-nobackup`
  excluded them at creation, and sweeping them into the daily set is the B2 transaction blowup
  this job exists to prevent. The transition table of `tests/test_longhorn_reconcile.py`
  holds the way out to `default`, and the weekly property of
  `tests/test_longhorn_reconcile_labels.py` holds the way out to a shard. A volume
  on no list that carries `default` as well as `no-backup`, or a shard as well as `no-backup`,
  ends in `default` alone whatever its class, and a weekly-listed one ends in its shard alone.
  Longhorn already backs it up, and the `no-backup` group runs no job.

## How the tag is built: its own Flux tag, one builder, and the tier lists in tiers.json

- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml` and
  `depends_on: [longhorn]`, because its objects live in the `longhorn-system` namespace that
  `longhorn`'s vendored file creates. It is a tag of its own, not part of `longhorn`, because its ConfigMap
  renders from `containers_list`: inside `longhorn`, every claim or tier change would change a
  forward-only tag. This tag is not forward-only and prunes by default.
- **One builder, four files.** `k8s/roles/longhorn-reconcile/builder.py` renders them
  (`docs/deploy/homelab-render.md`, *A role's builder*). `cronjob.yaml` is the job,
  `configmap.yaml` carries the script, the modules it imports and `tiers.json`, `rbac.yaml` is the ServiceAccount and its grants,
  and `admission-policy.yaml` narrows them.
- **`tiers.json` is the role's three tier lists.** `k8s/roles/longhorn-reconcile/defaults/main.yml`
  derives `k3s_longhorn_r2_volumes`, `k3s_longhorn_weekly_volumes` and
  `k3s_longhorn_nobackup_volumes` from `containers_list` with `longhorn_r2_claims`,
  `longhorn_weekly_claims` and `longhorn_nobackup_claims`. The ConfigMap renders the three keys,
  and the docs generators, the catalogue and the tier tests resolve the same expressions through
  `scripts/lib/service_tiers.py:resolved_tier_lists`.
  `tests/test_longhorn_reconcile_render.py::test_the_configmap_tiers_are_the_three_lists_of_the_role_defaults`
  holds the two forms equal. The script reads `r2` for each Volume's `spec.backupTargetName`
  and `weekly` and `nobackup` for the group labels.
- **Claims are `namespace/pvcName`.** The script reads the PVC a Volume CR serves from
  `status.kubernetesStatus`. A volume that serves none reads as `/`, is on no list, and is
  left alone.
