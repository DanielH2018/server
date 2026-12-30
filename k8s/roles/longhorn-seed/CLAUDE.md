# longhorn-seed — the hourly job that backs up each weekly-shard volume that is due

A CronJob in `longhorn-system` that seeds each weekly-shard volume that is due
(`k8s/roles/longhorn-seed/files/longhorn_seed.py:plan`). A volume is due when it has no backup
outside state `Error`, or when the newest one is older than 174 h
(`k8s/roles/longhorn-seed/files/longhorn_seed.py:REPEAT_AFTER_S`). A weekly shard's
RecurringJob runs on one weekday and never repeats a run. Without this job, a new volume waits
up to seven days for its first off-site copy, and a volume whose backup failed or was skipped
waits seven more. An early backup is Longhorn's own *Create Backup* button, which the job then
counts as the volume's newest copy.

The seed carries the shard's RecurringJob label, so the health check counts it as the job's
own backup, and the job's retain prunes it.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=longhorn-seed` gates the rollout
- **Image:** `python` (`k8s_python_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claims:** none (no PVC)
<!-- /generated_from -->

## What it writes, and how often (the autonomous-role contract)

The job runs hourly at minute 47 (`k8s/roles/longhorn-seed/defaults/main.yml:longhorn_seed_k8s_schedule`),
thirty minutes after `longhorn-reconcile` moves a volume into its shard. It also runs once per
role revision as a gate Job in `longhorn-seed-verify`. It changes state with no human in the
loop, so its authority is written here to keep a later edit from widening it.

- **Scope.** It creates one Snapshot and one Backup per seed, both named
  `seed-<volume uuid>-<UTC day>`, and nothing else. It never deletes and never patches. It picks
  only a volume whose one group label is a `weekly-backup-d<N>` shard and that is due, attached
  or detached
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed_properties.py::test_a_seed_is_always_a_due_lone_weekly_shard_on_a_usable_target`).
  A copy 174 h old or younger is left alone
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_weekly_copy_is_repeated_once_it_is_older_than_174_hours`).
  A name carries the day, so it never matches an old Snapshot
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_an_old_snapshot_name_is_never_reused`).
- **Mode.** `k8s/roles/longhorn-seed/defaults/main.yml:longhorn_seed_k8s_suspend` is the lever.
  Setting it `true` stops every scheduled run; the gate Job still runs once per revision.
- **Abort valves.** One seed per run and four seed Backups per 24 hours, against the B2
  daily caps that every RecurringJob shares
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed_properties.py::test_the_caps_bound_every_run`).
  A disarmed or unavailable target holds the volume back. A Snapshot that is not ready within
  240 seconds fails the run with no Backup requested. Each later run holds that volume while
  its seed Snapshot stays unready, so one volume Longhorn cannot snapshot never stops the rest
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_stuck_seed_snapshot_holds_only_its_own_volume`).
- **A failed backup holds its target until the next UTC day.** A Backup in state `Error` does not
  count as a copy, and Longhorn never retries it. While one to the same target was created today,
  the job seeds nothing there, because B2's daily caps reset at 00:00 UTC
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_failure_today_holds_every_volume_on_that_target`).
  From the next day the volume is due again, after every volume that has not failed since its
  last good backup
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_failing_volume_waits_behind_one_that_has_not_failed`).
- **Authoritative sources.** The Volume, Backup, Snapshot, BackupTarget and RecurringJob CRs, listed
  through the job's ServiceAccount. `k8s/roles/longhorn-seed/builder.py:rbac` grants exactly
  the calls the script makes
  (`tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py::test_the_longhorn_seed_role_grants_every_call_its_script_makes`).
- **Required evidence.** Each run prints one count line, then each held volume under its reason
  and each seed it made. Read them with
  `probe.py loki-query '{container="longhorn-seed"}'`. A run that fails for three hours fires
  `CronJobFailed` (`k8s/roles/observability/files/rules/pods.yaml`).
- **A held volume is `longhorn-backup-health`'s to report.** A run that only holds volumes
  exits 0, because the gate Job runs the same script and one stuck volume must not fail every
  revision. The health check reads the outcome instead. It reports a weekly volume whose newest
  Completed backup is past its own age limit, and it graces a volume with no Completed
  backup for `scripts/lib/longhorn_lib/longhorn_backup_health_logic.py:NO_COPY_GRACE_S` at
  most, then fires `LonghornBackupHealthFailed`. That covers every hold reason, a seed that
  keeps failing and a suspended job
  (`scripts/lib/tests/longhorn/test_longhorn_backup_health_properties.py::test_a_weekly_volume_with_no_copy_is_never_graced_past_30_hours`).
- **A rerun creates nothing.** A run after a seed finds the seed's Backup CR and reads the
  volume as not due (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_second_run_creates_nothing`).
  A run that overlaps one, or follows one that stopped between the two creates that day, takes the 409
  on a name already taken as created and finishes the seed rather than doubling it
  (`k8s/roles/longhorn-seed/tests/test_longhorn_seed.py::test_a_run_finishes_a_seed_whose_snapshot_another_run_created`).
- **Next-run review.** Before raising a cap, read a week of the job's count lines and
  Backblaze's *Caps & Alerts* page.

## How the tag is built: its own Flux tag and one builder

- **Flux applies it.** Its `containers_list` entry is in `k8s/services.yml` with
  `depends_on: [longhorn]`, because its objects live in the `longhorn-system` namespace that
  `longhorn`'s vendored file creates. It is not part of `longhorn-reconcile`, whose contract
  keeps its RBAC at `list` and `patch` on volumes.
- **One builder, three files.** `k8s/roles/longhorn-seed/builder.py` renders `cronjob.yaml`,
  `rbac.yaml` and `configmap.yaml`. The ConfigMap carries the script and every module it
  imports (`scripts/renderer/builders/payload.py:role_scripts`).
- **The label names are a contract.** The script imports the group-label prefix, the shard
  prefix and the B2 target name from `scripts/lib/longhorn_lib/longhorn_backups.py`, which the
  backup readers use too. An edit to that module therefore reruns this role's gate Job.
