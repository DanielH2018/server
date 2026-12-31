# longhorn-restore-drill — the restore drill's own Flux tag and its stamp ConfigMap

The tag that holds the daily restore drill's cluster objects: the empty ConfigMap
`longhorn-restore-drill-stamps` (`k8s/roles/longhorn-restore-drill/builder.py:stamps_configmap`),
the script ConfigMap, the CronJob, the ServiceAccount, the RBAC and the admission policy that
narrows it. The CronJob's `suspend` is
`false`
(`tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_cronjob_is_unsuspended_and_never_overlaps`),
and the *Mode* bullet below says why.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-restore-drill` gates the
  rollout
- **Images:** `python` (`k8s_python_image`), `alpine/k8s` (`k8s_kubectl_image`), `postgres`
  (`k8s_postgres_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `${DRILL}` (no declared tier (runtime claim named by a shell variable))
<!-- /generated_from -->

- **Flux applies it**, as a tag of its own with `depends_on: [longhorn]`. Its objects live in
  `homelab`, which the disaster-recovery order creates after `longhorn`
  (`tests/k8s/flux/test_step6_tags_render_into_created_namespaces.py`). It renders no Namespace.
- **Keep both annotations on the stamp ConfigMap**, `ssa: IfNotPresent` and `prune: disabled`
  (`tests/k8s/flux/test_restore_drill_stamps.py::test_the_stamp_configmap_renders_empty_with_both_annotations`).
  Deleting the ConfigMap is **operator-only**.

`k8s/roles/longhorn-restore-drill/docs/longhorn-restore-drill-record.md` holds each section's full text.

## What the drill is and what it writes (the autonomous-role contract)

The CronJob `longhorn-restore-drill` (`k8s/roles/longhorn-restore-drill/builder.py:cronjob`) runs
`templates/longhorn-restore-drill.sh.j2` at 12:10 and 14:10 UTC. Each run restores the newest
backup of ONE volume into a NEW volume, checks the data in a throwaway pod, and tears everything
down.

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
- **The probe pod carries the `run` label alone, adds no capability and sets no `Unconfined`
  seccomp or AppArmor profile.** The policy refuses any other shape, so give the probe a label
  or a profile and the policy in the same change
  (`tests/longhorn/test_longhorn_restore_drill_admission.py::test_a_write_outside_the_drills_shape_is_refused_by_its_one_rule`).
- **Keep the CEL to `has`, `all`, `in`, `startsWith`, `==`, list `+` and the ternary**, which
  cel-rust and cel-go evaluate alike. Nothing type-checks the CEL offline, so give each new
  comparison one object it admits and one it refuses in
  `tests/longhorn/test_longhorn_restore_drill_admission.py`.

## A SIGKILL leaves leftovers; a stuck one blocks every scheduled drill

- **The next run sweeps each leftover past the deadline plus grace**
  (`tests/longhorn/test_longhorn_restore_drill_state.py::test_the_next_run_sweeps_a_leftover_past_the_deadline_and_grace`).
  A delete that fails fails the run, so a stuck leftover blocks every scheduled drill
  (`tests/longhorn/test_longhorn_restore_drill_state.py::test_a_leftover_that_cannot_be_removed_fails_the_run_before_any_restore`).

## Two bounds: operator pin, one retry

- **An operator pin and one retry bound the drill**
  (`tests/longhorn/test_longhorn_restore_drill_retry.py::test_a_retry_already_spent_leaves_the_rotation_alone`).
  `k8s/roles/longhorn-restore-drill/docs/longhorn-restore-drill-record.md` gives the reason for each.
- **A volume that restores empty fails the drill, with no exception**
  (`tests/longhorn/test_longhorn_restore_drill_empty_restore.py::test_a_volume_that_restores_empty_fails_and_stamps_nothing`).
  Give a claim that may stay empty the `longhorn-nobackup` class.

## The drill never spends the B2 download cap a weekly backup needs

- **Keep both slots after the day's backup jobs.** B2's daily download cap resets at 00:00 UTC, so
  a drill that ran first could spend it
  (`tests/longhorn/test_longhorn_restore_drill.py::test_both_drill_slots_follow_the_days_backup_jobs_and_clear_each_other`).
- **The second run of a day restores from B2 only inside
  `k3s_longhorn_restore_drill_b2_daily_budget_bytes`**, and takes an R2 volume otherwise
  (`tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_the_second_run_of_a_day_restores_only_what_the_budget_leaves`).
- **A restore that met the cap reads `NOT TESTED` and does not page as a failed restore**
  (`tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_capped_retry_stops_at_once_and_is_not_recorded_as_a_failed_restore`).
- **A retry that only reports a missing `volume.cfg` still pages**, because a lost file reads the same
  (`tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_retry_that_never_reads_volume_cfg_names_the_cap_and_still_pages`).

## The schedule is the post-deploy gate; no gate Job runs a restore

- **Never add a `flux_cronjob_gates` copy of the drill**, which would run a second real
  restore. `homelab/gate: schedule` makes `probe.py health` read the newest firing
  (`scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_schedule_gate.py::test_no_job_past_one_schedule_period_of_the_apply_fails`).

## The probe checks every SQLite file and Postgres directory

- **Every SQLite file must pass `PRAGMA integrity_check`, and every Postgres directory must
  start and pass `pg_checksums --check`**, or the run fails before the success stamps
  (`tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_corrupt_database_fails_the_drill_and_stamps_no_success`).
- **A Postgres database made without page checksums reads bad**, because nothing can check its
  pages (`tests/longhorn/test_longhorn_restore_drill_postgres.py::test_a_database_that_starts_but_whose_pages_fail_or_lack_checksums_reads_bad`).
- **A file the probe cannot read fails the run**
  (`tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_file_the_probe_cannot_read_ends_it_red`).
- **A volume with fewer databases than its `sqlite.<pvc>` or `postgres.<pvc>` stamp fails the run
  and keeps the stamp**
  (`tests/longhorn/test_longhorn_restore_drill_database_count.py::test_a_volume_with_one_database_fewer_fails_and_keeps_its_stamps`).
  The operator removes the key after a deliberate drop. `k3s_longhorn_restore_drill_workspace_pvcs`
  names the exempt volumes.
- **The `postgres` container runs `k8s_postgres_image`**, so the databases' major upgrade
  moves the drill.

## Required evidence is the pod log; the runner image is BusyBox

- **Read the verdict lines with `probe.py loki-query --since 1d '{container="longhorn-restore-drill"}'`**,
  and compare `probe=<n>s` with the 300-second bound before raising it.
- **Write the script for BusyBox `mktemp`, `date`, `sort` and `stat`**
  (`tests/longhorn/test_longhorn_restore_drill_image.py::test_a_suffixed_mktemp_template_passes_on_the_host_and_fails_under_the_image`).

## The drill's keys live in defaults/main.yml; the census names its ConfigMap and CronJob

- **The `k3s_longhorn_restore_drill_*` keys and their `DECIDED:` markers live in
  `defaults/main.yml`**, because a host package renders without a k8s role's defaults.
- **`scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists the ConfigMap and the
  CronJob**, so a render that drops either fails `promote.py check-bundle`.
