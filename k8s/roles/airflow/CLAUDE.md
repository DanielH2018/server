# airflow — nightly rollups of short-retention sources into a Postgres warehouse

Airflow 3 with the KubernetesExecutor, plus one Postgres holding the metadata database and the
`warehouse` database Grafana reads. See `docs/services/airflow-warehouse.md` for why the warehouse exists, the decisions behind it and
the catalogue of what each DAG loads.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=airflow` gates the rollout
- **Images:** `ghcr.io/danielh2018/airflow` (built here), `postgres` (`k8s_postgres_image`)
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
  `nfl_pbp`, partitions by season instead; its `check` reads each season back through
  `check_day`'s `partitions` and still records the day it ran. A table rebuilt whole each
  run, such as `nfl_win_probability`'s predictions, has no partition: its load replaces
  whole tables through
  `k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:replace_tables`, and its
  `check` reads them back with `check_day`'s `whole_tables`.
- **Each load creates its schema through `ensure_schema`**, which takes an advisory lock
  first: concurrent `GRANT`s on one catalog row fail with "tuple concurrently updated". It
  grants the schema to the connected database's `<database>_reader`, so it serves the
  warehouse and the sports-db store alike.
- **A `check` task after each `load` reads the day back.** It fails the run on a missing key
  or a value out of bounds, and only logs a gap.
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

## The image takes the `dags` and `dbt` folders whole; the builder holds the shared env

- DAGs: `k8s/roles/airflow/files/dags/`. The build copies that folder and `files/dbt/` whole,
  so a new file under either needs no other edit. A folder gives the build its `.py`, `.sql`
  and `.yml` files alone (`scripts/renderer/builders/image_context.py:FOLDER_SUFFIXES`), and
  `tests/services/apps/test_airflow_task_image.py::test_the_build_context_holds_every_tracked_dag_and_dbt_file`
  fails on a tracked file the image would leave out. A file outside the two folders is a key
  under `image_builder_builds` in `defaults/main.yml` and a `COPY` in the Dockerfile.

## A change to what a DAG loads reaches only later runs; the operator reruns a day with `airflow tasks clear`

- **To rerun a day**, clear its run in the UI. `catchup` already queues every day since
  `start_date` that the source still holds, at most four at once.

- **A change to what a DAG loads reaches only the runs after it deploys.** Airflow never
  reruns a run that succeeded, so every day loaded before keeps the old values. To reload
  them, the operator runs
  `sudo k3s kubectl -n homelab exec deploy/airflow-scheduler -c airflow-scheduler -- airflow tasks clear <dag_id> --yes`
  once the new image is live. A cleared day the source no longer wholly holds
  skips its `load`, so its old rows stay as they were.

- **A run's ID names the day after the one it loads.** `scheduled__2026-11-09T00:00:00+00:00`
  is the run whose `logical_date`, and so whose data day, is 2026-11-08.

## How the role is built: three Deployments, DAGs baked into the image, three additive fences

- **A DAG edit rolls every Airflow pod,** and a DAG that fails to import fails the image build.
- **No DAG processor runs.** The scheduler pod's `airflow-dag-parse` init container parses the
  DAG files once at each start, and retires a DAG the image no longer holds. The files change
  only with the image, which rolls the pod. So the UI shows the Dag Processor as unhealthy.
  A DAG file that fails to parse at a start keeps the version the database holds.
- **The scheduler's first init container runs `airflow db migrate`.** The api-server waits
  in `airflow db check-migrations` before it starts. The scheduler is `Recreate`, so two
  migrators never run at once.
- **Task pods hold no metadata credential.** The `airflow` Postgres role is the image's
  superuser, so only the api-server and scheduler hold its password.
  `k8s/roles/airflow/builder.py:pod_template_configmap` gives task pods the execution-API URL,
  the `warehouse` connection as `warehouse_writer`, which owns that database alone and
  cannot connect to `airflow`, and the `sports` connection to sports-db as `sports_writer`.
  A source's own credential, such as `GITHUB_TOKEN`, reaches only the `load` that reads it,
  through `secret_env`. The airflow Secret carries `sports_db_writer_password` as `SPORTS_WRITER_PASSWORD`. Their
  image is the scheduler's, written into the ConfigMap's text.
  `tests/services/apps/test_airflow_task_image.py::test_the_task_pods_name_the_schedulers_image_at_ghcr`
  holds the two equal.
- **A task that needs more memory asks for it through `executor_config`,** and none names an image.
- **Three additive fences.** `networkpolicy-fences.yaml`, which the renderer writes from the
  services entry, admits `airflow-task` to 8080, from the entry's
  `netpol_from`. The same file admits `blackbox-exporter` to the scheduler's health server on 8974, from the entry's
  `airflow-scheduler` item under `netpol_fences`; that port also sets the containerPort, the
  `airflow-scheduler` Service and the server's own port.
  The Postgres fence (`scripts/renderer/builders/postgres.py:callers_networkpolicy`) admits the three Airflow apps
  and observability's Grafana to 5432. A source a DAG reads needs an allow for
  `app: airflow-task` in its own fence, after a caller census (ADR 0009). Prometheus's is
  netpol-baseline's `prometheus-callers`. A grant for a source in another role is a PR of its
  own whenever this role's PR also changes its `containers_list` entry's edges: the
  render-diff gate refuses one PR that both adds a `dependsOn` edge onto a tag and changes
  that tag's render.
- **Backed up daily to R2** (`r2_backup_claims`, ADR 0007).

## A policy describes the one pod shape the scheduler writes

- **`k8s/roles/airflow/builder.py:task_pod_policy` checks each pod the scheduler's
  ServiceAccount writes**
  (`tests/services/apps/test_airflow_task_admission.py::test_a_pod_of_another_shape_fails_its_one_rule`).
- **A credential a DAG names in `secret_env` is also an entry in
  `k8s/roles/airflow/builder.py:TASK_SECRET_KEYS`**
  (`tests/services/apps/test_airflow_task_admission.py::test_every_pod_a_dag_asks_for_is_admitted`).
- **The binding's action is `Deny`** (`tests/services/apps/test_airflow_task_admission.py::test_the_binding_refuses_what_the_policy_names`).
  The API server refuses a pod that fails a validation, or on which an expression errors, and the
  message names the rule. To read the refusals, run
  `probe.py loki-query '{namespace="homelab", pod=~"airflow-scheduler.*"} |= "airflow-task-pods"'`.

## A move to the next Postgres major is a phase default, `airflow_k8s_postgres_phase`

[`docs/recovery/upgrades/postgres-upgrade.md`](../../../docs/recovery/upgrades/postgres-upgrade.md)
has the three phases, the steps and where airflow and sports-db differ. Both roles end a move together.

## Read a task's state from Airflow and its log from Loki

- **Read a task's state from Airflow, never from Loki.** The operator reads a run's task
  states with the same `exec` and `airflow tasks states-for-dag-run <dag_id> <run_id>`, or in the
  UI's Runs tab.

- **A task's log lives in loki-homelab, not in Airflow.** The task's supervisor writes every
  log line, the exception and its frames included, to the pod's stdout as JSON. The scheduler
  deletes the pod as soon as it exits, and the api-server has no right to read a pod's log, so
  the UI's log view holds no task log. A task that fails still exits 0, so its pod goes
  too. `AIRFLOW__KUBERNETES_EXECUTOR__DELETE_WORKER_PODS_ON_FAILURE` is `True`, so the
  scheduler also deletes a pod whose container crashed, such as an OOM kill. The provider's
  default would keep that pod.

- **Every task pod lingers 15 seconds after its task exits,** so that Alloy ships its log
  (`tests/services/apps/test_airflow_task_log_linger.py::test_the_task_pod_outlives_alloys_file_sync_after_the_task_exits`).

- **A task instance's page has a `Logs in Grafana` button, under *Details* in *Extra Links*.** It opens that attempt's pod in
  Explore, around the time the attempt ran. The api-server builds the link when the page loads
  (`k8s/roles/airflow/files/airflow_plugins/loki_log_link.py`), from the attempt's `hostname` in the
  metadata database. An attempt that no pod ran has no link.

- **To find one task attempt's log without the UI**, query the `loki-homelab` datasource. A
  task's pod is named for its DAG and task, with `_` written as `-`, and each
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

- **`airflow_github_token` is a fine-grained GitHub token** with read-only access to this
  repo's Actions, issues, metadata and pull requests. It expires; to rotate it, the operator
  makes a new one with the same access, takes the steps of
  `docs/deploy/secret-rotation.md`, *Rotating a value the cluster reads*, and deletes the old one on
  GitHub once the new one deploys.

- **A warehouse DAG that misses a day pages through Healthchecks.io.** A new warehouse DAG joins
  `k8s/roles/airflow/files/dags/homelab_warehouse/freshness.py:WAREHOUSE_DAGS`, and
  `k8s/roles/airflow/tests/test_freshness.py::test_every_dag_that_records_its_check_is_watched`
  fails until it does. To find what missed a day, read the ping's body in the Healthchecks.io
  console, then the DAG's runs in Airflow.

- **A dead scheduler pages as `AirflowSchedulerDown`.** The `blackbox-extra` job probes the
  scheduler's own health server, which answers 503 when its heartbeat is stale or its job is not
  RUNNING, and the probe fails on it or when the server does not answer
  (`k8s/roles/observability/files/rules/extra-probes.yaml:DECIDED: the airflow probe has its own rule`).
  The rule waits 10 minutes, so the weekly reboot does not page.
