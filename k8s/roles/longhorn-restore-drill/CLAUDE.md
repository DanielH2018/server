# longhorn-restore-drill — the restore drill's own Flux tag and its stamp ConfigMap

The tag that holds the nightly restore drill's cluster objects: the empty ConfigMap
`longhorn-restore-drill-stamps` (`k8s/roles/longhorn-restore-drill/builder.py:stamps_configmap`),
the script ConfigMap, the CronJob, the ServiceAccount, the RBAC and the admission policy that
narrows it. The CronJob's `suspend` is
`false`
(`tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_cronjob_is_unsuspended_and_never_overlaps`),
and the *Mode* bullet below says why.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-restore-drill` gates the
  rollout
- **Images:** `alpine/k8s` (`longhorn_restore_drill_runner_image`), `python`
  (`k3s_longhorn_restore_drill_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `${DRILL}` (no declared tier (runtime claim named by a shell variable))
<!-- /generated_from -->

- **Flux applies it**, as a tag of its own with `depends_on: [longhorn]`. Its objects live in
  `homelab`, which the disaster-recovery order creates after `longhorn`
  (`tests/k8s/flux/test_step6_tags_render_into_created_namespaces.py`). It renders no Namespace.
- **Keep both annotations on the stamp ConfigMap**, `ssa: IfNotPresent` and `prune: disabled`
  (`tests/k8s/flux/test_restore_drill_stamps.py::test_the_stamp_configmap_renders_empty_with_both_annotations`).
  Deleting the ConfigMap is **operator-only**.
- **Keep `longhorn_drill_namespace` equal to `k3s_longhorn_restore_drill_namespace`**
  (`tests/k8s/flux/test_restore_drill_stamps.py::test_the_stamp_namespace_equals_the_host_drills`).

`docs/recovery/drills/longhorn-restore-drill-record.md` holds each section's full text.

## What the drill is and what it writes (the autonomous-role contract)

The CronJob `longhorn-restore-drill` (`k8s/roles/longhorn-restore-drill/builder.py:cronjob`) runs
`templates/longhorn-restore-drill.sh.j2` at 04:10 UTC. It restores the newest backup of ONE
volume into a NEW volume, checks the data in a throwaway pod, and tears everything down.

- **Scope.** It creates and deletes only objects named `restore-drill-<pvc>`, sweeps older
  leftovers, and patches the stamp ConfigMap. It never touches the live volume.
  `k8s/roles/longhorn-restore-drill/builder.py:rbac` grants exactly the calls the script makes
  (`tests/k8s/rbac/test_rbac_against_script_drill.py::test_the_drill_role_grants_every_call_its_script_makes`).
- **Mode.** `suspend` in `k8s/roles/longhorn-restore-drill/builder.py:cronjob` is the lever, and it is `false`
  (`tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_cronjob_is_unsuspended_and_never_overlaps`).
  Setting it `true` is the first step of any revert that restores the host cron.
- **Abort valves.** `activeDeadlineSeconds` is the restore timeout plus the probe's 300-second
  bound plus a 600-second margin
  (`tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_deadline_clears_the_restore_timeout_plus_the_probe_bound`).
- **Hand runs are operator-only.** A pinned run stamps `success.<pvc>` and not `last-success`.
- **Next-run review.** Before widening scope, read a week of pod logs for retries and `FAIL:`.

## An admission policy narrows the drill's writes; a test evaluates its CEL

- **A new write in the script needs a matching clause in
  `k8s/roles/longhorn-restore-drill/builder.py:admission_policy`**
  (`tests/longhorn/test_longhorn_restore_drill_admission.py::test_every_write_the_drill_makes_is_admitted`).
- **Keep the CEL to `has`, `all`, `in`, `startsWith`, `==`, list `+` and the ternary**, which
  cel-rust and cel-go evaluate alike. `scripts/validate/validate_lib/policy_cel_types.py`
  type-checks each `object` comparison against the PV, PVC and pod schemas, in the commit hook
  and in CI. No offline check types the Longhorn Volume rule, because no core schema covers
  that CRD.

## A SIGKILL leaves leftovers; a stuck one blocks every nightly drill

- **The next run sweeps each leftover past the deadline plus grace**
  (`tests/longhorn/test_longhorn_restore_drill_state.py::test_the_next_run_sweeps_a_leftover_past_the_deadline_and_grace`).
  A delete that fails fails the run, so a stuck leftover blocks every nightly drill.

## Three bounds: operator pin, empty-restore waiver, one retry

- **An operator pin, an empty-restore waiver and one retry bound the drill**
  (`tests/longhorn/test_longhorn_restore_drill_retry.py::test_a_retry_already_spent_leaves_the_rotation_alone`).
  `docs/hosts/k3s-node-plane-crons-and-incidents.md` derives them.

## The schedule is the post-deploy gate; no gate Job runs a restore

- **Never add a `flux_cronjob_gates` copy of the drill**, which would run a second real
  restore. `homelab/gate: schedule` makes `probe.py health` read the newest firing
  (`scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_schedule_gate.py::test_no_job_past_one_schedule_period_of_the_apply_fails`).

## The probe checks every SQLite file and Postgres directory

- **Every SQLite file must pass `PRAGMA integrity_check`, and every Postgres directory must
  start**, or the run fails before the success stamps
  (`tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_corrupt_database_fails_the_drill_and_stamps_no_success`).
- **The `postgres` container runs `airflow_k8s_postgres_image`**, so an Airflow major
  upgrade moves the drill.

## Required evidence is the pod log; the runner image is BusyBox

- **Read the verdict lines with `probe.py loki-query '{container="longhorn-restore-drill"}'`**,
  and compare `probe=<n>s` with the 300-second bound before raising it.
- **Write the script for BusyBox `mktemp`, `date`, `sort` and `stat`**
  (`tests/longhorn/test_longhorn_restore_drill_image.py::test_a_suffixed_mktemp_template_passes_on_the_host_and_fails_under_the_image`).

## The drill's keys live in defaults/main.yml; the census names its ConfigMap and CronJob

- **The `k3s_longhorn_restore_drill_*` keys and their `DECIDED:` markers live in
  `defaults/main.yml`**, because a host package renders without a k8s role's defaults.
- **`scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists the ConfigMap and the
  CronJob**, so a render that drops either fails `promote.py check-bundle`.
