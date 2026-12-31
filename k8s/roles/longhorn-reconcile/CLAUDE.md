# longhorn-reconcile — the hourly job that holds each volume in its backup tier

A CronJob in `longhorn-system` that labels Longhorn Volume CRs with the recurring-job group
their tier names and sets each Volume's backup target
(`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:plan`). It is the only writer of
those labels. A patch that moves a volume into another tier also stamps the time it moved, which
`longhorn-backup-health` reads.

It does not touch the CSI sidecar Deployments
(`k8s/roles/longhorn-reconcile/tests/test_longhorn_reconcile_render.py::test_the_role_grants_nothing_on_deployments`).
Their memory request is the `longhorn` role's `system-managed-csi-components-resource-limits`
Setting (`k8s/roles/longhorn/defaults/main.yml:k3s_longhorn_csi_sidecar_memory_request`), which
longhorn-manager enforces. The manager clears any other value on its hourly tick, so a patch
from this job rolls each of the four Deployments about twice an hour. Do not add a
Deployment write here.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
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
  - A JSON merge patch on a `volumes.longhorn.io` object for its tier. It touches only the label keys
    `recurring-job-group.longhorn.io/{default, no-backup, weekly-backup-d0..d6}`, the per-job
    label `recurring-job.longhorn.io/trim`, `spec.backupTargetName` and the annotation below.
    One tier patch per volume that must change, labels, target and annotation together. The
    script never writes a `recurring-job-group.longhorn.io/trim` key.
  - A patch that moves a volume into another tier, a different set of group labels or
    another backup target, also sets the annotation `homelab/tier-since` to the run's
    time (`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:tier_of`).
    `longhorn-backup-health` counts the volume's grace, the tier's age limit, from it. An explicit
    `default` on an unlabelled volume is no move and stamps nothing.
- **The tier lists and the claim's class decide the group**
  (`k8s/roles/longhorn-reconcile/files/longhorn_reconcile.py:listed_group`). A claim on the
  no-backup list, or of class `longhorn-nobackup`, goes to `no-backup`. A weekly claim goes to
  its shard, and an `r2` claim to `default`
  (`tests/test_longhorn_reconcile.py::test_each_group_transition_writes_the_live_labels`).
- **A claim on no list keeps its group and its target**, so a retired app's volume stays where
  it is (`tests/test_longhorn_reconcile_labels.py::test_an_unlisted_claim_keeps_its_group`).
  A `longhorn` claim whose volume has no group label gets `default`, so a new app is backed up
  without a list entry. A volume that holds two groups ends in one, and a backed-up group wins
  over `no-backup`, which runs no job.
- **The rule covers only `longhorn` and `longhorn-nobackup` claims that the PVC list holds.**
  A volume with no claim, one whose claim cannot be read and one of another class keep their
  labels and target. A restore drill's volume and a hand recovery's volume are
  `longhorn-static`, and they must stay in `no-backup`.
- **The trim label goes on every volume the rule covers, and stays.** Longhorn's
  `filesystem-trim` skips a detached volume by itself
  (`tests/test_longhorn_reconcile.py::test_the_trim_label_goes_on_every_volume_the_rule_covers`).
- **A converged cluster gets no write.** The run reads the Volume list and the PVC list, plans,
  and patches only what differs. `tests/test_longhorn_reconcile.py::test_a_second_run_changes_nothing`
  proves it, and the gate Job's `homelab/rerun-safe` names that test.
- **Only a listed claim's target moves.** An `r2` claim moves to `r2`. A weekly or no-backup
  claim on `r2` returns to `default`, the B2 target. Any other volume keeps its target, a blank
  one included: normalising a blank target to `default` would patch every volume on the first
  run. `tests/test_longhorn_reconcile.py::test_each_target_transition_writes_the_live_target_name`
  holds the table.

## Report-only first; RBAC stays at list and patch; a claim on two lists stops the run

- **Report-only first.** `longhorn_reconcile.py --report-only` makes the same two reads and
  prints `would patch ...` lines with no write. Run it with a read-only credential before a
  change to the script or to a tier list; on a converged cluster it prints no `would patch`
  line.
- **RBAC is the verbs the script calls. The target arm adds none.** `list` and `patch` on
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
- **A claim on two tier lists stops the run before any write.** Such a claim has no one tier.
- **A weekly or `r2` claim of class `longhorn-nobackup` fails the run, and its volume is left
  alone.** The rule would take it out of its backup without a word. Every other volume is
  reconciled first, and the error names the claim and the two ways out
  (`tests/test_longhorn_reconcile.py::test_a_claim_listed_for_a_backup_on_the_no_backup_class_fails_the_run_and_is_left_alone`).
  So a claim moves to `longhorn` before it takes a backup list entry
  (`docs/adr/background/longhorn-backup-tiering.md`, *Moving `livesync-data` onto the weekly
  tier*).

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
  holds the two forms equal. The script reads all three for the group labels and the backup
  target.
- **Claims are `namespace/pvcName`.** The script reads the PVC a Volume CR serves from
  `status.kubernetesStatus`. A volume that serves none reads as `/`, which no PVC matches.
