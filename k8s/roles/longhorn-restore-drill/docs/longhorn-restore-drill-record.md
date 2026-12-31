# Longhorn Restore Drill

The `longhorn-restore-drill` CronJob restores Longhorn backups into throwaway volumes, to prove
that they restore. This page gives the mechanism of each part of the drill, the reasons for it and
the tests that enforce it. `k8s/roles/longhorn-restore-drill/CLAUDE.md` holds the rules for
editing the role.

## The tag, the stamp ConfigMap and the drill namespace

- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml` and
  `depends_on: [longhorn]`.
- **It is a tag of its own, not part of `longhorn`.** The drill's objects live in `homelab`.
  The disaster-recovery order waits on `longhorn` at step 6, and nothing creates `homelab`
  until step 8, so a `homelab` object in `longhorn` would stall step 6.
  `tests/k8s/flux/test_step6_tags_render_into_created_namespaces.py` holds that. The
  generated `homelab-namespace` kind gives this tag its `dependsOn`, so it waits for `homelab`.
- **The tag renders no Namespace.** A Namespace object here would be a second writer of
  `homelab` beside the generated `homelab-namespace` kind.
- **The stamp ConfigMap carries two annotations.** `kustomize.toolkit.fluxcd.io/ssa: IfNotPresent`
  makes Flux create it once and never revert the drill's writes to its data.
  `kustomize.toolkit.fluxcd.io/prune: disabled` keeps it when a render drops it, because the
  tag prunes like any per-tag Kustomization and no render restores its state.
  `tests/k8s/flux/test_restore_drill_stamps.py::test_the_stamp_configmap_renders_empty_with_both_annotations`
  holds both.
- **A revert of the tag leaves the ConfigMap live**, because `prune: disabled` keeps it.
  Deleting it is **operator-only**.

## What the drill is and what it writes (the autonomous-role contract)

The CronJob `longhorn-restore-drill` (`k8s/roles/longhorn-restore-drill/builder.py:cronjob`) runs
`templates/longhorn-restore-drill.sh.j2` from the script ConfigMap at 12:10 and 14:10 UTC. Each
run restores the newest backup of ONE volume into a NEW volume, mounts it in a throwaway pod,
checks the data is real, and tears everything down.

- **Scope.** It creates and deletes the Volume, PV, PVC and probe pod named
  `restore-drill-<pvc>`, and patches the stamp ConfigMap. It never touches the live volume. It
  also deletes those objects for any `restore-drill-` Volume older than the Job's deadline plus
  its grace period, whichever PVC that Volume restored.
  `k8s/roles/longhorn-restore-drill/builder.py:rbac` grants exactly the calls the script makes.
  `tests/k8s/rbac/test_rbac_against_script_drill.py::test_the_drill_role_grants_every_call_its_script_makes`
  holds that.
- **Mode.** `suspend` in `k8s/roles/longhorn-restore-drill/builder.py:cronjob` is the lever, and it is `false`. Both runners
  name their restore `restore-drill-${PVC}` and `cleanup()` deletes that name on every exit, so a
  scheduled run beside a host-cron run could tear down the other's restore. The host cron file is
  gone, so the CronJob is the only runner. Setting `suspend: true` again is the first step of any
  revert that restores the host cron. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_cronjob_is_unsuspended_and_never_overlaps`.
- **Abort valves.** The Job's `activeDeadlineSeconds` is the restore timeout plus the probe pod's
  300-second bound plus a 600-second margin. The kubelet's SIGTERM at the deadline runs the
  script's `cleanup` through its TERM trap, within the 300-second grace period. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_deadline.py::test_the_deadline_clears_the_restore_timeout_plus_the_probe_bound`.
- **Hand runs are operator-only.** The agent's kubeconfig cannot create a Job. The plain and the
  pinned form are in `docs/recovery/longhorn-disaster-recovery.md`, *Running the restore test by hand*,
  and both run outside the 12:10 and 14:10 UTC slots. A pinned run stamps `success.<pvc>` and not
  `last-success`, so it proves the volume without hiding a dead schedule from the freshness check. A
  hand run leaves the published candidate list whole, so the coverage check's window keeps its size.
- **Next-run review.** Before widening scope, read the last week of pod logs for the retries
  and the `FAIL:` lines.

## An admission policy narrows the drill's writes; a test evaluates its CEL

- **An admission policy narrows the PV, Volume, PVC and pod writes.** RBAC cannot match a name
  prefix, so the ClusterRole grants create, patch and delete on every PersistentVolume, the Roles
  grant create, patch and delete on every Longhorn Volume and every claim in `homelab`, and create
  and delete on every pod there. The ValidatingAdmissionPolicy in
  `k8s/roles/longhorn-restore-drill/builder.py:admission_policy` refuses, in `Deny` mode, any such write by the drill's
  ServiceAccount that is not the shape the script creates. Each PV must be named
  `restore-drill-*`, use the `driver.longhorn.io` CSI driver, and carry its own name as its
  `volumeHandle`, so it cannot point at a live Longhorn volume. Each Volume and claim must be
  named `restore-drill-*`, read from the old object on a delete, because deleting a live Volume
  loses its data. Each Volume must carry the `no-backup` group label and no `dataSource`, which
  would clone a live Longhorn volume. Each claim must bind the PV
  of its own name and carry no `dataSource` or `dataSourceRef`, so it cannot clone a live claim.
  Each pod must be named
  `restore-drill-*` and run as the default ServiceAccount with no token mounted. It may mount
  only emptyDir volumes and `restore-drill-*` claims, read no Secret into its environment, run
  no privileged container, and share no host namespace. It may add no Linux capability and set no
  `Unconfined` seccomp or AppArmor profile. Its one label is `run`, which `kubectl run` sets, so
  it matches no app's selector. The probe pod sets
  `automountServiceAccountToken: false`, so admission injects no token volume and the volumes can
  be an allowlist. The policy's match condition names the
  drill's ServiceAccount alone, so it never refuses Flux. A refused create fails the run with
  kubectl's message in the `FAIL:` line. ENFORCED:
  `tests/k8s/rbac/test_rbac_against_script_drill.py::test_the_admission_policy_matches_every_pv_and_pod_write_the_script_makes`,
  `tests/k8s/rbac/test_rbac_against_script_drill.py::test_the_admission_policy_denies_for_the_drill_service_account_alone`,
  `tests/longhorn/test_longhorn_restore_drill_admission.py::test_every_write_the_drill_makes_is_admitted`,
  `tests/longhorn/test_longhorn_restore_drill_admission.py::test_a_write_outside_the_drills_shape_is_refused_by_its_one_rule`.
  Those tests evaluate the policy's CEL with cel-rust (`tests/_admission_cel.py`) against the
  Volume, PV, claim and probe pod a passing run of the script creates, and against one changed
  field per guarded clause. Keep the CEL to what cel-rust and the API server's cel-go evaluate
  alike: `has`, `all`, `in`, `startsWith`, `==`, list `+` and the ternary operator. The
  evaluator does not type-check the CEL against the API schema.
  `scripts/validate/validate_lib/policy_cel_types.py` checks the types of the PV, claim and pod
  comparisons in the commit hook and in CI. Nothing offline types the Longhorn Volume rule, so a type
  error there surfaces only when the API server receives the policy. To check that, run a server-side
  dry run as the drill's ServiceAccount, which is operator-only.

## A SIGKILL leaves leftovers; a stuck one blocks every scheduled drill

- **The next run sweeps what a SIGKILL leaves.** A TERM pending while bash parses a `$(` runs no
  trap, so SIGKILL skips `cleanup`. Bash offers no setting that closes this race, and an OOM kill
  or a lost node skips `cleanup` the same way. The next run tears down each older leftover before
  it reads the candidates, and logs a `SWEPT:` line. A delete that fails or outlasts
  `longhorn_restore_drill_delete_timeout_seconds` fails the run and keeps the Volume, which is how
  the next run finds the leftover again. A stuck leftover, such as a pod Terminating on a lost node,
  therefore blocks every scheduled drill and the stamps it refreshes, with a `FAIL:` line each run,
  until check 7 reports `last-success` as stale. A younger Volume stays, because it can belong to a
  live hand run. The sweep deletes no Backup, because the drill creates its Volume in the
  `no-backup` group and a leftover is never backed up. Longhorn's label rule would otherwise put
  the Volume in `default`, and `allow-recurring-job-while-volume-detached` lets the daily tick back
  up a detached Volume. The tier classifier reads no Volume label, so the role doc's *At a glance* reports this
  claim with no declared tier. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_admission.py::test_every_write_the_drill_makes_is_admitted`,
  `tests/longhorn/test_longhorn_restore_drill_state.py::test_the_next_run_sweeps_a_leftover_past_the_deadline_and_grace`,
  `tests/longhorn/test_longhorn_restore_drill_state.py::test_a_volume_a_live_run_can_hold_is_not_swept`,
  `tests/longhorn/test_longhorn_restore_drill_state.py::test_a_leftover_that_cannot_be_removed_fails_the_run_before_any_restore`.

## Three bounds: operator pin, empty-restore waiver, one retry

- **The drill's three bounds** are an operator pin, an empty-restore waiver with a size ceiling and
  one retry per failure. A test holds each. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_operator_pin.py::test_a_pin_drills_that_volume_not_the_rotations_pick`,
  `tests/longhorn/test_longhorn_restore_drill_empty_waiver.py::test_an_undeclared_volume_that_restores_empty_fails_and_stamps_nothing`,
  `tests/longhorn/test_longhorn_restore_drill_empty_waiver.py::test_a_filled_declared_volume_fails_and_stamps_nothing`,
  `tests/longhorn/test_longhorn_restore_drill_retry.py::test_a_retry_already_spent_leaves_the_rotation_alone`.
- **The pin** is `RESTORE_DRILL_PIN` in the container, which `create job` cannot set, so the pinned form
  adds it to a rendered Job. A pinned run ignores the B2 budget, and the scheduled runs later that UTC
  day count it.
- **A volume that is allowed to be empty** has its name in `k3s_longhorn_restore_drill_empty_ok_pvcs`, in
  `k8s/roles/longhorn-restore-drill/defaults/main.yml`. The drill then waives its two content
  assertions for that volume, and checks everything else. The waiver holds only while the source
  volume's `status.actualSize` stays under `k3s_longhorn_restore_drill_empty_ok_max_actual_bytes`, in
  the same file. Without that ceiling, an empty restore of a filled volume would count as proven.
- **A failed attempt is retried on the next run, once per failure.** A failed restore from B2 waits for
  the next UTC day, because B2's daily cap may be what failed it. The `retries.<pvc>` key bounds it: a
  volume that fails its retry waits for its own turn. `LonghornRestoreTestFailed` pages that volume. It
  reads the `failing.<pvc>` key, the first retry since the volume's last pass.

## How the drill chooses a volume

- **The candidates** are every volume that carries a `recurring-job-group.longhorn.io/*` label other than
  `no-backup`, the selector that check 4 of backup health uses.
- **The least recently attempted candidate goes next**, not the least recently succeeded one. A volume
  that fails every drill would otherwise be picked every run, and no other volume would have a turn.
- **A candidate with no Completed backup is skipped**, because check 4 already pages for it.
- **A volume over `k3s_longhorn_restore_drill_max_actual_bytes` is skipped**, and written to the
  `excluded_oversize` key. Without that key, a volume that grows past the cap would leave the rotation
  and the coverage check together.
- **A volume with no claim is skipped**, because the drill restores into a claim in the source volume's
  namespace. It is written to `excluded_nopvc`. A volume that is over the cap and has no claim is in
  `excluded_oversize` only.

## Which checks read the drill's stamps

The state is the ConfigMap `longhorn-restore-drill-stamps` in `homelab`. The drill reads it once per run
and writes each stamp with a merge `patch`. Its Role grants `get` and `patch` on that one ConfigMap.

| ConfigMap key | Value |
|---|---|
| `last-success` | the epoch of the last passing drill |
| `candidates` | one PVC per line |
| `excluded_oversize` | one `<volume><TAB><actualSize>` per line |
| `excluded_nopvc` | one volume per line |
| `seen.<pvc>` | the epoch the drill first saw the candidate |
| `success.<pvc>` | the epoch of the candidate's last passing drill |
| `sqlite.<pvc>`, `postgres.<pvc>` | `<epoch> checked=<n>`, the databases of each kind on the last passing drill; only the drill reads these |
| `attempts.<pvc>`, `retries.<pvc>` | the epoch of the last attempt and retry; only the drill reads these |
| `failing.<pvc>` | the epoch of the first retry since the candidate's last pass, which check 13 compares with `success.<pvc>` |

- **Check 7 is liveness.** It pages when `last-success` is missing, unparseable, or older than
  `k3s_longhorn_restore_drill_max_age_days`.
- **Check 8 is coverage.** It pages, by name, for any candidate whose `success.<pvc>` key is missing or
  older than one day per candidate plus `k3s_longhorn_restore_drill_coverage_slack_days`. It measures the
  grace per volume, from `seen.<pvc>`, so a volume that joins the backup set later does not page at
  once. A candidate with no `seen.<pvc>` key takes the ConfigMap's `creationTimestamp`. When the
  candidate list is non-empty and no candidate has a seen entry, the check pages at once, because the
  drill's state did not persist.
- **Check 13 names a volume that failed its drill and the one retry.** `LonghornRestoreTestFailed` pages
  it, one alert per volume, about an hour after the failed retry starts.
- **The heartbeat also pages each line of the two `excluded` keys**, and clears on the next drill run after
  the cause is gone.
- **Gate 2 of `docs/recovery/upgrades/longhorn-upgrade.md` and `docs/reference/state.md` read the same
  ConfigMap.** An absent ConfigMap, or one with no `last-success`, is a drill that has never passed. A
  failed read is its own fault: the heartbeat reports a failed fetch, the gate exits 69, and the state
  page marks the row unreadable.
- **A missing ConfigMap fails the run** with `stamp ConfigMap absent`. A failed patch fails it before the
  restore starts.

## The drill never spends the B2 download cap a weekly backup needs

- **Both slots follow the day's backup jobs.** On 2026-12-27 the drill restored `karakeep-data` at
  02:10 UTC and `livesync-data` at 04:10 UTC, both from B2. Together they spent B2's daily download
  cap, and `weekly-backup-d0` then failed on all three of its volumes at 04:30. The cap counts per
  UTC day, so a drill that starts after the backup jobs cannot take it from them. The slots also
  follow the trim and the Sunday reboots. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill.py::test_both_drill_slots_follow_the_days_backup_jobs_and_clear_each_other`.
- **A budget bounds the day's B2 restores.**
  `k8s/roles/longhorn-restore-drill/defaults/main.yml:k3s_longhorn_restore_drill_b2_daily_budget_bytes`
  holds it, with what it was measured from. The drill counts each backup's `status.size`, which is
  uncompressed and so is the most a restore can download. The two days it was measured from:
  `jellyfin-config` alone, a 2,736 MiB backup, received 1.31 GB and passed. `karakeep-data` and
  `livesync-data`, 2,800 and 656 MiB, received 1.78 GB and spent the cap.
  The day's first B2 restore may be any volume, so `karakeep-data` and `jellyfin-config` keep their turn. After it, a run takes the
  least recently tried volume that is on R2 or still fits. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_the_second_run_of_a_day_restores_only_what_the_budget_leaves`,
  `tests/longhorn/test_longhorn_restore_drill_b2_budget_properties.py::test_no_second_b2_restore_of_a_day_passes_the_budget_and_nothing_is_kept_out_for_good`.
- **A B2 restore that did not pass closes B2 until the next UTC day**, because it may have met the
  cap. Its one retry waits for that day. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_restore_that_failed_today_waits_for_the_next_day_to_be_retried`.
- **A spent cap reads as a spent cap.** The restore wait reads Longhorn's `FailedRestore` events on
  the Volume. When one names an exceeded cap, the run stops, its `FAIL:` line says the backup was
  `NOT TESTED`, and it leaves `failing.<pvc>` as it was, so `LonghornRestoreTestFailed` does not
  page. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_capped_retry_stops_at_once_and_is_not_recorded_as_a_failed_restore`.
- **A missing `volume.cfg` is ambiguous, so it still pages after the retry.** Longhorn reports any
  error on that file as a missing file: a spent cap, a lost file or a network fault. The drill keeps
  waiting, because Longhorn retries a restore that did not start. At the timeout the `FAIL:` line
  says `NOT TESTED` and names the cap as one cause. The retry runs on a later UTC day, so a second
  such failure is weak evidence of a spent cap. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_retry_that_never_reads_volume_cfg_names_the_cap_and_still_pages`,
  `tests/longhorn/test_longhorn_restore_drill_b2_budget.py::test_a_restore_error_that_is_not_this_runs_cap_does_not_end_the_wait`.

## The schedule is the post-deploy gate; no gate Job runs a restore

- **The schedule is the post-deploy gate.** No gate Job runs the drill per revision, because a
  copy would run a real restore beside the scheduled one. The CronJob carries
  `homelab/gate: schedule`, and `probe.py health longhorn-restore-drill` reads it. With no Job
  yet, the gate passes for one schedule period after Flux first applied the revision and fails
  after that. With a Job, the gate reads the newest firing, which must have succeeded within two
  periods. ENFORCED:
  `scripts/diagnostics/tests/probe_health/test_probe_health_cronjob_schedule_gate.py::test_no_job_past_one_schedule_period_of_the_apply_fails`,
  `tests/deploy/test_cronjob_only_roles_include_the_gate.py::test_the_schedule_gate_marker_names_exactly_the_ungated_roles`.

## The probe checks every SQLite file and Postgres directory

- **SQLite databases must pass `PRAGMA integrity_check`.** A block snapshot taken mid-write can
  restore cleanly and still hold a corrupt database. The probe pod checks every file with a
  SQLite header. It also checks every non-empty file that has a `-wal`, `-shm` or `-journal` file
  beside it, whatever its header holds, because a database that lost its first page has no
  header. Any result but `ok` fails the run before the success stamps. A database
  the read-only mount cannot open, because it has a hot `-journal` or a `-wal` without `-shm`,
  is copied with its sidecars into the pod's emptyDir and checked there. The run writes
  `sqlite.<pvc>` as `<epoch> checked=<n>` on a pass only. A probe log with no
  summary line fails the run. The probe image (`k8s_python_image`) is
  a Python Alpine image, for Python's `sqlite3` module. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_corrupt_database_fails_the_drill_and_stamps_no_success`,
  `tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_the_probe_reports_a_corrupt_database_as_bad`,
  `tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_database_that_lost_its_first_page_reads_bad_by_its_sidecar`.
- **A read error fails the run.** The same program reads every regular file to its end and counts
  the files and bytes of the `PASS:` line from that read. A file it cannot read, or a directory it
  cannot list, ends it non-zero, and the drill fails with `probe pod Failed`. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_a_file_the_probe_cannot_read_ends_it_red`.
- **Postgres data directories must start, answer a catalog query and pass `pg_checksums`.** The
  probe pod's second container, `postgres`, runs `k8s_postgres_image`, so the databases' major upgrade moves the
  drill with it. It finds each data directory by its `global/pg_control` file or its `pg_wal`
  directory, so one that lost either marker, or its `PG_VERSION`, is started and reads as bad. It
  copies each directory into the scratch emptyDir, because the restore mounts read-only. Then it chowns the
  copy, drops `postmaster.pid` and starts it with `postgres --single`. A catalog query reads a few
  pages only, so `pg_checksums --check` then reads every page of every table and index. It runs
  after the start, because it refuses a database that was not shut down, and because the start
  repairs a page the snapshot caught half-written. The check passes only on a
  `pg_class` count and a block count. A database made without page checksums reads bad. The check
  never asserts a clean shutdown, because a snapshot of a running server
  reads "in production" and recovers on start. The drill reads both containers' logs, and a
  `postgres bad` line or a missing `postgres_checked=` summary fails the run before the success
  stamps. A pass writes `postgres.<pvc>` as `<epoch> checked=<n>`, and the `PASS:` line carries
  `postgres_ok=<n>`. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_postgres.py::test_a_postgres_directory_that_does_not_start_fails_the_drill`,
  `tests/longhorn/test_longhorn_restore_drill_postgres.py::test_a_directory_that_lost_a_marker_is_checked_and_reads_bad`,
  `tests/longhorn/test_longhorn_restore_drill_postgres.py::test_a_database_that_starts_but_whose_pages_fail_or_lack_checksums_reads_bad`.
- **A volume may not hold fewer databases than its stamps record.** The integrity checks cannot
  see a database that is missing, or one that lost its header and has no file beside it. The drill
  therefore compares the SQLite and the Postgres count with `sqlite.<pvc>` and `postgres.<pvc>`,
  and a lower count fails the run. Only a pass writes the stamps, so the comparison is always with
  the last passed turn, and the retry after a lower count fails too. A volume with no stamp sets
  its first count on its first pass.
  When a service dropped a database on purpose, remove the stamp key the `FAIL:` line names. The
  line carries the exact command. This is **operator-only**:

  ```bash
  sudo k3s kubectl -n homelab patch configmap longhorn-restore-drill-stamps --type merge \
    -p '{"data":{"sqlite.<pvc>":null}}'
  ```

  For a Postgres directory, the key is `postgres.<pvc>`. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_database_count.py::test_a_volume_with_one_database_fewer_fails_and_keeps_its_stamps`.
- **The operator's workspace volumes are exempt from the count check, and one gap stays there.**
  `k8s/roles/longhorn-restore-drill/defaults/main.yml:k3s_longhorn_restore_drill_workspace_pvcs`
  names the JupyterLab and code-server workspaces, where deleting a scratch database is normal
  use. On those two volumes the drill does not notice a missing database, or one that lost its
  header and has no file beside it. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_database_count.py::test_a_workspace_volume_may_hold_fewer_databases`.
- **The probe's scratch emptyDir is capped.** Its `sizeLimit` is
  `k8s/roles/longhorn-restore-drill/defaults/main.yml:k3s_longhorn_restore_drill_max_actual_bytes`,
  the candidates' `actualSize` cap, which also bounds an operator-pinned run. A database copied
  there for the read-write check therefore always fits. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_sqlite.py::test_the_probe_pod_runs_the_program_over_a_read_only_mount`.

## Required evidence is the pod log; the runner image is BusyBox

- **Required evidence.** The pod log, with each verdict line prefixed `longhorn-restore-drill:`.
  The `PASS:` line and the stuck-probe `FAIL:` line carry `probe=<n>s`, which is the time the
  probe pod's 300-second bound limits, image pull included. Compare it against the bound for the
  largest SQLite candidates before raising the bound.
  `k8s/roles/longhorn-restore-drill/templates/longhorn-restore-drill.sh.j2:DECIDED: the probe bound stays 300 s, MEASURED`
  holds the measured `probe=` range and the value at which to raise the bound.
  Read it with `probe.py loki-query --since 1d '{container="longhorn-restore-drill"}'`. Backup health's check
  7 reads the stamp ConfigMap's `last-success`, and checks 8 and 13 read the per-volume keys, so a
  drill that stops running, or a volume that fails twice, pages through the stamps and not through
  the log.
- **The image runs BusyBox.** The runner is `alpine/k8s` (`k8s_kubectl_image`),
  whose `mktemp`, `date`, `sort` and `stat` are BusyBox applets over musl. The script tests run
  the script inside that digest as well. ENFORCED:
  `tests/longhorn/test_longhorn_restore_drill_image.py::test_a_suffixed_mktemp_template_passes_on_the_host_and_fails_under_the_image`.

## The drill's keys live in defaults/main.yml; the census names its ConfigMap and CronJob

- **The drill's keys live here.** The `k3s_longhorn_restore_drill_*` keys are in
  `defaults/main.yml`. A host package renders without a k8s role's defaults, so no host file can
  read one.
- **The `DECIDED:` markers sit beside the keys** in `defaults/main.yml`: the 4 GiB size cap,
  the 2700-second timeout and the 1 GiB daily B2 budget. The script keeps its own, including the
  candidate list published from the full eligible set and the pinned run that leaves the global
  stamp alone.
- **The census names the ConfigMap and the CronJob.**
  `scripts/deploy_tools/bundle_census.py:NAMED_MEMBERS` lists both, so a published render that
  drops either fails `promote.py check-bundle`.
