# airflow — nightly rollups of short-retention sources into a Postgres warehouse

Airflow 3 with the KubernetesExecutor, plus one Postgres holding the metadata database and the
`warehouse` database Grafana reads. See repo-root `CLAUDE.md` for shared conventions, and
`docs/services/airflow-warehouse.md` for why the warehouse exists, the decisions behind it and
the catalogue of what each DAG loads.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=airflow` gates the rollout
- **Images:** `ghcr.io/danielh2018/airflow` (built here), `ghcr.io/danielh2018/sports` (built
  here), `postgres` (`k8s_postgres_image`)
- **Route:** `airflow.<domain>` · `airflow.local.<domain>`, Authelia two_factor
- **Claim:** `airflow-postgres-data-19` (daily -> R2)
<!-- /generated_from -->

## Every DAG follows these rules

- **A daily rollup is one call to
  `k8s/roles/airflow/files/dags/homelab_warehouse/airflow_dag.py:daily_rollup`.** It builds
  the `load` and `check` tasks, the schedule and the retries. The DAG's file passes only what is
  its own: the cron, the first day, the tables, and the functions that read a day and judge it
  (`k8s/roles/airflow/tests/test_freshness.py::test_only_the_shared_job_schedules_a_daily_interval`).
- **One partition per day, replaced in one transaction**
  (`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:load_day`). A rerun
  or a backfill is always safe. A source that revises whole seasons, such as
  `nfl_player_week`, partitions by season instead; its `check` reads the season back through
  `check_day`'s `partition` and still records the day it ran. A table rebuilt whole each
  run, such as `nfl_win_probability`'s predictions, has no partition: its load replaces
  whole tables through
  `k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:replace_tables`, and its
  `check` reads them back with `check_day`'s `whole_tables`.
- **Each load creates its schema through `ensure_schema`**, which takes an advisory lock
  first: concurrent `GRANT`s on one catalog row fail with "tuple concurrently updated". It
  grants the schema to the connected database's `<database>_reader`, so it serves the
  warehouse and the sports-db store alike.
- **A `check` task after each `load` reads the day back.** It fails the run on a missing key,
  an hour-long gap or a value out of bounds.
- **A day the source no longer wholly holds is skipped, not loaded.** The function that reads
  it raises `k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:DayNotHeld`.
  Prometheus' size cap can delete a day before its 30-day time cap does, so
  `k8s/roles/airflow/files/dags/homelab_warehouse/prom_rollup.py:held_window` reads the
  oldest sample live.
- **Transforms stay stdlib-only and Airflow-free**, so the role's tests import them without
  Airflow. Those tests run against recorded source responses in
  `k8s/roles/airflow/tests/fixtures/`. `airflow_dag.py` is the one module in
  `homelab_warehouse/` that imports Airflow.
- **A source is read by ClusterIP, never through a route.** A task pod retries a refused
  connection, because kube-router admits a new pod a few seconds late.
- **A new DAG, not a new task, for a new rollup.** Airflow creates no task instance for a task
  added to runs that already succeeded, so a new task in an old DAG loads only from its first
  new run. A new DAG's `catchup` backfills every day the source holds.

## A DAG file is a key under `image_builder_builds` and a `cp` in the Dockerfile; the builder holds the shared env

- DAGs: `k8s/roles/airflow/files/dags/`. A new file in the build context is a key under
  `image_builder_builds` in `defaults/main.yml` and a `cp` in the Dockerfile.
- Manifests: `k8s/roles/airflow/builder.py`. `_env` holds the env every Airflow container
  shares, `_container` the mounts, and `_wait_for_migrations` the migration wait.
- Resources, the claim and the Secret: `k8s/roles/airflow/defaults/main.yml`. The Postgres pin
  is `k8s_postgres_image` in `k8s/vars.yml`.

## A change to what a DAG loads reaches only later runs; the operator reruns a day with `airflow tasks clear`

- **To rerun a day**, clear its run in the UI. `catchup` already queues every day since
  `start_date` that the source still holds, at most four at once.

- **A change to what a DAG loads reaches only the runs after it deploys.** Airflow never
  reruns a run that succeeded, so every day loaded before keeps the old values. To reload
  them, the operator runs `airflow tasks clear <dag_id> --yes` in the `airflow-scheduler`
  container once the new image is live. A cleared day the source no longer wholly holds
  skips its `load`, so its old rows stay as they were.

- **A run's ID names the day after the one it loads.** `scheduled__2026-11-09T00:00:00+00:00`
  is the run whose `logical_date`, and so whose data day, is 2026-11-08.

## How the role is built: four Deployments, DAGs baked into the image, three additive fences

- **Four Deployments.** `airflow` is the api-server: the UI behind Authelia two_factor, and
  the execution API every task pod reports to. `airflow-scheduler` launches one pod per task.
  `airflow-dag-processor` parses the DAGs. `airflow-postgres` holds both databases on
  `airflow-postgres-data-19`. Each prefers daniel-server
  (`k8s/roles/airflow/defaults/main.yml:airflow_k8s_node`).
- **The DAGs are baked into the image.** `k8s/roles/airflow/templates/Dockerfile.j2` copies
  `files/dags/` to `/opt/dags` and runs `k8s/roles/airflow/files/check_dags.py`, so a DAG that
  fails to import fails the build. A DAG edit moves the content tag, and the next promotion
  rolls every Airflow pod. `k8s/roles/airflow/files/dags/homelab_warehouse/` holds the DAGs'
  shared code. `.airflowignore` keeps the dag-processor from parsing it, and the image's
  `PYTHONPATH` makes it importable, because Airflow 3 does not put the DAG folder on
  `sys.path`.
- **The scheduler's init container runs `airflow db migrate`.** The api-server and the
  dag-processor wait in `airflow db check-migrations` before they start. The scheduler is
  `Recreate`, so two migrators never run at once.
- **Task pods hold no metadata credential.** The `airflow` Postgres role is the image's
  superuser, so only the api-server, scheduler and dag-processor hold its password.
  `k8s/roles/airflow/builder.py:pod_template_configmap` gives task pods the execution-API URL,
  the `warehouse` connection as `warehouse_writer`, which owns that database alone and
  cannot connect to `airflow`, and the `sports` connection to sports-db as `sports_writer`.
  A source's own credential, such as `HA_TOKEN`, reaches only the `load` that reads it,
  through `secret_env`. The airflow Secret carries `sports_db_writer_password` as `SPORTS_WRITER_PASSWORD`. Their
  image is the scheduler's, written into the ConfigMap's text.
  `tests/services/apps/test_airflow_task_image.py::test_the_task_pod_template_names_the_schedulers_image_at_ghcr`
  holds the two equal.
- **A task that needs more than the stdlib runs on the `sports` image.** The role builds it
  from `k8s/roles/airflow/templates/Dockerfile-sports.j2`, which includes Airflow's Dockerfile
  and adds dbt in its own venv at `/opt/dbt`. Polars and a pinned nflreadpy come from
  `k8s/templates/Dockerfile-sports-python.j2`, which the jupyterlab role's image includes too, so a
  notebook imports the versions a DAG does
  (`tests/services/apps/test_jupyterlab.py::test_the_notebook_image_installs_the_sports_stack_the_task_image_does`).
  It includes the
  Dockerfile rather than naming Airflow's GHCR tag in a `FROM`, because a pull request builds
  its images unpushed, so a new Airflow tag is not yet there to pull. Both images therefore bake
  the same DAGs
  (`tests/services/apps/test_airflow_task_image.py::test_the_sports_image_bakes_every_file_the_airflow_image_does`).
  A task selects it with an `executor_config` whose `base` container names
  `os.environ.get("SPORTS_IMAGE")`. `k8s/roles/airflow/builder.py:_env` gives every Airflow
  container that env; the
  dag-processor reads it when it parses the DAG
  (`tests/services/apps/test_airflow_task_image.py::test_the_dag_processor_and_task_pods_name_the_sports_image_at_ghcr`).
  This needs no RBAC, where a KubernetesPodOperator would need a grant to create pods.
- **The dbt project is `k8s/roles/airflow/files/dbt/`**, which the sports image holds at
  `/opt/sports-dbt`. Its build context is flat, so a new project file is a key under the
  `sports` build's `image_builder_context_files` and a `cp` into its directory in
  `Dockerfile-sports.j2`
  (`tests/services/apps/test_airflow_task_image.py::test_the_sports_image_copies_every_dbt_project_file_to_its_directory`).
  The image build runs `dbt parse`, so a model that will not parse fails the build.
- **Three additive fences.** `networkpolicy.yaml`, which `k8s/roles/airflow/builder.py:manifests`
  writes, admits `airflow-task` and `airflow-dag-processor` to 8080, from the entry's
  `netpol_from`. The same file admits `blackbox-exporter` to the scheduler's health server on 8974, from the entry's
  `airflow-scheduler` item under `netpol_fences`; that port also sets the containerPort, the
  `airflow-scheduler` Service and the server's own port.
  `airflow-postgres-callers` (`scripts/renderer/builders/postgres.py:callers_networkpolicy`) admits the four Airflow apps,
  the `airflow-db-clean` CronJob's pods and observability's Grafana to 5432. A source a DAG reads needs an allow for
  `app: airflow-task` in its own fence, after a caller census (ADR 0009). Prometheus's is
  netpol-baseline's `prometheus-callers`. A grant for a source in another role is a PR of its
  own whenever this role's PR also changes its `containers_list` entry's edges: the
  render-diff gate refuses one PR that both adds a `dependsOn` edge onto a tag and changes
  that tag's render.
- **Backed up daily to R2.** The entry's `r2_backup_claims` puts the claim on the daily tier
  beside the home-critical volumes. The warehouse holds daily history its sources discard:
  Scrutiny keeps about six days and Home Assistant's recorder seven, so a week-old restore
  would lose days no backfill can re-derive. ADR 0007 records the exception.

## A policy describes the one pod shape the scheduler writes

- **`k8s/roles/airflow/builder.py:task_pod_policy` checks each pod the scheduler's
  ServiceAccount writes.** It reads the `app: airflow-task` label before and after the write.
  A task pod runs the `airflow` or `sports`
  image, unprivileged, as `airflow-task`, with `emptyDir` volumes and no added capability.
- **A credential a DAG names in `secret_env` is also an entry in
  `k8s/roles/airflow/builder.py:TASK_SECRET_KEYS`**
  (`tests/services/apps/test_airflow_task_admission.py::test_every_pod_a_dag_asks_for_is_admitted`).
- **The binding's action is `Audit`.** The API server writes each failed validation, and each
  expression that errors, to its audit log under `validation.policy.admission.k8s.io/validation_failure`.
  To read them, run
  `probe.py loki-query '{job="k8s-audit"} |= "validation_failure" |= "airflow-task-pods"'`.
  `backup_spend_rollup`'s `load` is the one expected entry, because it mounts a token.

## A move to the next Postgres major is a phase default, `airflow_k8s_postgres_phase`

- **`off` serves one instance, `migrate` restores it into a second instance, and `cutover` serves from the next major.**
  While the phase is `off`, the role declares no next image and no next claim. To start a move,
  set the phase to `migrate` and add `airflow_k8s_postgres_next_image` and
  `airflow_k8s_postgres_next_claim`, the next major's pin and a new claim name.
  `scripts/renderer/builders/postgres.py:upgrade` reads them only outside `off`.
  `scripts/renderer/builders/postgres.py:manifests` renders the successor, `<name>-next`, on the next claim in
  `migrate`. Its one init script, `scripts/renderer/job_files/pg_restore_from_old.sh`,
  pipes `pg_dumpall` from `airflow-postgres` into the local server, then compares roles, databases,
  extensions and an exact `count(*)` per table. It leaves `$PGDATA/RESTORE_INCOMPLETE` until
  every step passes, and the next pod stays unready while that file exists
  (`tests/services/apps/test_postgres_upgrade.py::test_a_next_major_instance_is_unready_while_the_restore_marker_exists`).
- **`cutover` keeps the old claim as the rollback point.** `airflow-postgres` serves from the next
  image and claim, and the old claim stays declared and unmounted. A later PR ends the move, for
  this role and sports-db together, because both run `k8s_postgres_image`:
  it moves the next image into `k8s_postgres_image`, the next claim into
  `airflow_k8s_postgres_claim`, sets the phase back to `off`, removes the old claim from
  `k8s/services.yml`, repoints `k8s_autodeploy_snapshot_pvcs` and removes the next keys from the
  defaults, and carries a `Removes-Object:` line in a commit message for the old PVC.
  The renderer labels every claim `kustomize.toolkit.fluxcd.io/prune: disabled`, so the merge
  leaves the old PVC and its volume in place. Once that PR settles, the operator deletes the
  claim with `sudo k3s kubectl -n homelab delete pvc <old claim>`, and the StorageClass's
  `Delete` policy removes the volume. Do it before the next 03:30 UTC `daily-backup`: a claim
  that left its tier list joins the `default` group, which that job backs up even detached.
- **A `migrate` PR declares its outage in a commit message, pushed before its first `land.sh`.** `migrate` scales the scheduler
  to 0, so the blackbox probe of its health server fails the alert plane of
  `probe.py health airflow` while every workload is healthy. With the line
  `Intended-Outage: airflow http://airflow-scheduler.homelab.svc.cluster.local:8974/health` the
  landing ends `VERDICT: intended-outage`, and without it `unhealthy`. Any other failing input
  still ends it `unhealthy` (`docs/deploy/landing/landing.md`, *A PR that stops a workload on
  purpose*). Before `cutover`, check that the successor's pod is Ready.
- **A change that leaves `off` also lists the next claim under `r2_backup_claims` in `k8s/services.yml`.** A `longhorn` claim in no tier list backs up daily to B2.

## Read a task's state from Airflow and its log from Loki

- **Read a task's state from Airflow, never from Loki.** The operator reads a run's task
  states with `airflow tasks states-for-dag-run <dag_id> <run_id>`, run by `kubectl exec`
  in the `airflow-scheduler` container, or in the UI's Runs tab.

- **A task's log lives in loki-homelab, not in Airflow.** The task's supervisor writes every
  log line, the exception and its frames included, to the pod's stdout as JSON. The scheduler
  deletes the pod as soon as it exits, and the UI's log view reads only the pod's own file, so
  the view is empty for a finished task. A task that fails still exits 0, so its pod goes
  too. `AIRFLOW__KUBERNETES_EXECUTOR__DELETE_WORKER_PODS_ON_FAILURE` is `True`, so the
  scheduler also deletes a pod whose container crashed, such as an OOM kill. The provider's
  default would keep that pod.

- **Every task pod lingers 15 seconds after its task exits.** Alloy publishes discovered pods
  at most once every 5 seconds and re-globs their log files every 10. Kubelet removes a
  pod's log file when the pod is deleted, so a pod gone before Alloy opens its file leaves
  nothing in Loki. The `base` container's command in
  `k8s/roles/airflow/builder.py:pod_template_configmap` runs the image's entrypoint, sleeps,
  then exits with the task's status
  (`tests/services/apps/test_airflow_task_log_linger.py::test_the_task_pod_outlives_alloys_file_sync_after_the_task_exits`,
  `tests/services/apps/test_airflow_task_log_linger.py::test_the_executors_args_reach_the_entrypoint_and_its_status_is_the_pods`).

- **To read one task attempt's log in Grafana**, open Explore on the `loki-homelab`
  datasource. A task's pod is named for its DAG and task, with `_` written as `-`, and each
  attempt has its own pod. First find the attempt's pod: its `Executing workload` line names
  the run and the attempt in its `log_path`.

  ```logql
  {namespace="homelab", container="base", pod=~"dns-daily-rollup-load-.+"}
    |= "run_id=scheduled__2026-11-12T01:25:00+00:00/task_id=load/attempt=2.log"
  ```

  Then read that pod's whole stream, which holds the entrypoint's and the supervisor's lines
  as well as the task's: `{namespace="homelab", pod="dns-daily-rollup-load-8a92tku8"}`.
  Loki keeps it for `loki_homelab_retention`
  (`k8s/roles/loki-homelab/defaults/main.yml:loki_homelab_retention`). A filter such as
  `| json | run_id="…"` drops the lines that carry no `run_id`.

- **The Postgres init script runs only on an empty data directory.** To rotate
  `airflow_postgres_password`, `airflow_warehouse_writer_password` or
  `airflow_warehouse_reader_password`, the operator runs `ALTER ROLE … PASSWORD` in the pod
  after the new value deploys. Nothing else changes the stored hash.

- **`airflow_ha_token` is a Home Assistant long-lived access token.** To rotate it, the
  operator makes a new one in HA's UI under their profile's Security tab, stores it as
  `docs/deploy/secret-rotation.md`, *Storing a value from a prompt*, shows, runs
  `cluster_vars.py write`, and deletes the old token in HA once the new one deploys.

- **`airflow_github_token` is a fine-grained GitHub token** with read-only access to this
  repo's Actions, issues, metadata and pull requests. It expires; to rotate it, the operator
  makes a new one with the same access, stores it the same way, runs `cluster_vars.py write`,
  and deletes the old one on GitHub once the new one deploys.

- **A warehouse DAG that misses a day pages through Healthchecks.io.** Each DAG's `check`
  is `k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:check_day`, which reads
  the day back, the season for `nfl_player_week`, or whole tables for `nfl_win_probability`, then fails the task on a problem or
  records the passed day in `meta.check_log`. A DAG keyed by season records the day it ran,
  so it needs a run every day, in season and out. A DAG that loads the sports-db store, such
  as `nfl_pbp`, reads the store back and records its pass in the warehouse through
  `check_day`'s `record_in`, so the one ledger survives a lost store, and a store outage names
  each sports DAG in the `/fail` ping. At 06:00 UTC `warehouse_freshness` pings the
  `airflow-warehouse-fresh` check, or its `/fail` naming each DAG with no passed record for
  yesterday, and Healthchecks.io also alerts when no ping
  comes. A new warehouse DAG joins
  `k8s/roles/airflow/files/dags/homelab_warehouse/freshness.py:WAREHOUSE_DAGS`;
  `k8s/roles/airflow/tests/test_freshness.py::test_every_dag_that_records_its_check_is_watched`
  fails until it does. To find what missed a day, read the ping's body in the Healthchecks.io
  console, then the DAG's runs in Airflow.

- **A dead scheduler pages as `AirflowSchedulerDown`.** The `blackbox-extra` job probes the
  scheduler's own health server, which answers 503 when its heartbeat is stale or its job is not
  RUNNING, and the probe fails on it or when the server does not answer
  (`k8s/roles/observability/files/rules/extra-probes.yaml:DECIDED: the airflow probe has its own rule`).
  The rule waits 10 minutes, so the weekly reboot does not page.

## Autonomous-role contract

The `airflow-db-clean` CronJob deletes rows from the metadata database with no human in the
loop (`k8s/roles/airflow/builder.py:db_clean_cronjob`).

- **Scope.** At 04:00 UTC on the 1st of each month it runs `airflow db clean
  --skip-archive --yes` on the `airflow` database, before a cutoff
  `k8s/roles/airflow/defaults/main.yml:airflow_k8s_db_clean_keep_days` back. Airflow keeps each DAG's newest run, so `catchup`
  queues nothing again. It never connects to the `warehouse` database. A run older than the
  cutoff can no longer be cleared from the UI; its warehouse rows stay.
- **Mode and arming.** Armed in every Postgres phase except `migrate`, which renders it suspended so nothing writes during the dump. To stop it otherwise, remove `cronjob-db-clean.yaml` from the builder. It has no per-revision gate Job: the role has Deployments, so the census does
  not require one, and its first scheduled run is the evidence.
- **Abort valves.** `activeDeadlineSeconds` (1800) bounds a hung run, and `backoffLimit: 0`
  stops a failed one from retrying.
- **Required evidence.** `AirflowDbCleanFailed`
  (`k8s/roles/observability/files/rules/pod-producers.yaml`) fires an hour after a scheduled run
  that has not succeeded. The run's log is in loki-homelab under `pod=~"airflow-db-clean-.+"`.
- **Next-run review.** After the first run, compare the size of the `airflow` database in
  Postgres with the month before; a run that frees nothing means the cutoff or the tables are
  wrong.

The `nfl_player_week` DAG's `drop_warehouse_copy` task drops a warehouse schema with no
human in the loop (`k8s/roles/airflow/files/dags/nfl_player_week.py`).

- **Scope.** After each run's `check` passes, it runs `DROP SCHEMA IF EXISTS nfl CASCADE` in
  the `warehouse` database only, which holds a copy of `nfl.player_week`. No
  warehouse DAG may take the `nfl` schema name, and nothing may build on it, while the task
  exists: `CASCADE` drops every dependent object.
- **Mode and arming.** Armed only once the sports store holds every season from 1999 to the
  current one (`k8s/roles/airflow/files/dags/homelab_warehouse/nfl_stats.py:missing_seasons`).
  Until then it logs the missing seasons and drops nothing. After the drop, each run is a no-op.
- **Required evidence.** In the warehouse, `SELECT to_regclass('nfl.player_week')` returns
  NULL and no `nfl` schema exists. The task's log is in loki-homelab under
  `pod=~"nfl-player-week-drop-warehouse-copy-.+"`.
- **Retirement.** Delete the task once that evidence holds, in the PR that closes issue
  #12579.
