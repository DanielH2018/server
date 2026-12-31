# Airflow Warehouse

Airflow 3 on daniel-server copies daily summaries from short-retention sources into a Postgres
warehouse every night, so Grafana can show trends over months instead of days.
`k8s/roles/airflow/CLAUDE.md` describes how the role is built and the rules every DAG follows. This
page says why the warehouse exists, what each DAG loads, the decisions behind it and its risks.

## Why every history store forgets

| Source | Retention |
|---|---|
| Prometheus, drive SMART readings included | 30d, with an 11GB size cap as the safety net |
| Claude Code OTEL telemetry | ~30d |
| GitHub PRs and CI runs | kept by GitHub, but costly to query live |
| Traefik and CrowdSec counters | Prometheus, as above |

## The DAGs

Grafana's "Homelab history" board
(`k8s/roles/observability/files/dashboards/Infrastructure/homelab-history.json`) reads the DAGs'
tables through the `Warehouse` datasource. `warehouse_freshness` runs each morning and pages through
Healthchecks.io when a DAG did not pass yesterday.

- **`prom_series_rollup`** loads `prom.series_daily`: one row per day, metric and key, with the day's
  min, mean, max and p95. Each metric is a `Rollup` row in
  `k8s/roles/airflow/files/dags/homelab_warehouse/prom_series.py:ROLLUPS`, which also sets what its
  `check` holds it to. A new Prometheus metric is a new row there and needs no DDL. A day with no
  row for a key the metric's `expected` names fails. An hour-long gap in one is logged and passes,
  because the source's own alert covers the outage. `daniel-pi5` is not expected, so its gaps show
  only in `max_gap_s`.
- **The `cpu_temp_c` and `ups_load_w` history reaches back before those rows existed.** Each load
  copies `prom.cpu_temp_daily` and `prom.ups_energy_daily` into `prom.series_daily`, and leaves a
  row already there alone. A copied temperature row has no `avg`, and a copied UPS row has no
  `min`, `max` or `p95`. A day's energy in kWh is the `ups_load_w` row's `avg * 24 / 1000`.
- **The Home Assistant sensor rows are keyed by entity**, such as `temperature_f` and
  `energy_kwh`, and come from the `hass_*` series Prometheus scrapes, so no task signs in to Home
  Assistant. Temperatures are converted to Fahrenheit. `unavailable_s` is the time Prometheus
  scraped Home Assistant and the sensor was not `hass_entity_available`, so a Prometheus outage
  shows in `samples` and not there. A sensor offline all day holds a row with no value, and the
  day passes, because Home Assistant alerts on the device. A sensor Home Assistant exports
  nothing for fails the day. A plug's energy for a day is its `energy_kwh` `max` less that of the
  previous day. Each load also copies `ha.sensor_daily` into these rows, which have no `p95`,
  `samples` or `max_gap_s`.
- **The `speed_*` rows are the line's download, upload and ping**, one row per test server. The
  speed-test app and Prometheus keep about a month of results, so these rows are the only long
  record.
- **The volume rows are filesystem usage of mounted claims**, from kubelet, not Longhorn's
  `actualSize` ([Longhorn for Cluster Storage](../adr/0006-longhorn-for-cluster-storage.md)).
  Kubelet reports only a claim that a running pod mounts, so a CronJob's claim has real gaps. The
  `volume_*` metrics check a floor on the row count and no gap.
- **`claude_usage_rollup`** loads `claude.usage_daily`: spend, tokens, sessions and active time,
  summed by node, entrypoint, model and type, so no session id or account reaches the warehouse.
  Claude Code exports one cumulative counter per session, so
  `k8s/roles/airflow/files/dags/homelab_warehouse/claude_usage.py:usage_rows` counts each session's
  rise from its last value before the day. It never uses PromQL's `increase()`, which drops every
  new session's first export. The series merge `without (instance)`, because a restarted collector
  re-exports each live session under a new `instance`. The baseline looks back eight days, past the
  collector's 168h `metric_expiration`. A day loads only once Prometheus holds those eight days, so
  the DAG backfills about two weeks, not three.
- **`edge_daily_rollup`** loads `edge.counts_daily`: Traefik's requests per entrypoint and per route
  by status code, CrowdSec's scenario overflows, AppSec requests and blocks and the bouncer's LAPI
  requests, and the day's highest active-decision count per origin. Each counter series counts its
  rise from its last value in the day before, and a drop counts as a restart
  (`k8s/roles/airflow/files/dags/homelab_warehouse/prom_rollup.py:series_increase`). Every label
  stays in the series' identity: the CrowdSec agent runs inside the Traefik pod, so each Traefik
  restart starts its counters under a new `instance`. The step is one minute, because a restart
  loses the rise between the last sample before it and the reset. `check` fails a day with fewer
  than `k8s/roles/airflow/files/dags/homelab_warehouse/edge_counts.py:MIN_DAILY_REQUESTS` Traefik
  requests or no bouncer requests, since both run all day.
- **`smart_daily_rollup`** loads `smart.attribute_daily`, one row per day, drive and SMART attribute,
  from `smartctl-exporter`'s series in Prometheus. A day's row is the reading in force at 00:00 UTC,
  so it is the drive's state as that day starts, and the day's writes are the next row minus this
  one. With no reading at midnight, the row is the first one taken later that day. The drive's key,
  `wwn`, is its serial number in lower case. The load refuses a day with no reading from a host, and
  skips a day before
  `k8s/roles/airflow/files/dags/homelab_warehouse/smart_history.py:FIRST_DAY`. Rows before that day
  came from Scrutiny, a retired tool. They carry six attributes that the exporter does not serve:
  `controller_busy_time`, `critical_comp_time`, `host_reads`, `host_writes`, `unsafe_shutdowns` and
  `warning_temp_time`.
- **`dns_daily_rollup`** loads `dns.counts_daily` from the series pihole-exporter gives
  Prometheus: each instance's total and blocked queries, its client count and each client's
  queries. The exporter's counts cover the last 24 hours, so the load reads their value at the
  day's end, and no task holds the Pi-hole admin password. The exporter lists 50 clients
  (`TOP_CLIENTS_COUNT`). A day whose list lacks a client the day counted is skipped, so a rerun
  of a day the exporter listed only ten clients on keeps the rows it holds. The `check` task
  fails the day on an instance with under 1000 queries, or whose clients add up to more than 2%
  over its total.
- **`github_daily_rollup`** loads `github.counts_daily`: merged PRs per author with their time to
  merge, and Actions runs per workflow and conclusion with their run time. The Actions API returns at most 1,000 runs for one filtered query, so the DAG reads
  runs an hour at a time and halves a fuller window. Every token of one user shares one quota, so it
  runs one day at a time at 02:00, and `load` raises to retry later when fewer than
  `k8s/roles/airflow/files/dags/homelab_warehouse/github_history.py:MIN_REMAINING` calls are left.
  Only `load` holds `airflow_github_token`, through its `executor_config`.
- **`nfl_pbp`, `sports_dbt` and `nfl_win_probability` work in the sports-db store,
  not the warehouse.** `nfl_pbp` writes NFL stats from nflverse into sports-db's `sports`
  database, and replaces a whole season per load rather than a day. `sports_dbt` builds the NFL dbt
  marts after `nfl_pbp` loads. `nfl_win_probability` refits the pre-game win-probability model
  after `nfl_pbp` loads and replaces `nfl_model.predictions` whole. Each `check` records its pass in
  this warehouse's `meta.check_log`, so `warehouse_freshness` watches them too.
  [Sports analytics](sports-analytics.md) says what each DAG loads.

## Decisions

- **Manifests come from the role's own `builder.py`, not the Helm chart.** No role uses Helm, and
  Flux applies only rendered output.
- **KubernetesExecutor.** No idle workers, and no Redis or Celery.
- **Three components:** api-server, scheduler and Postgres. The DAG files are parsed once at each
  scheduler start, by an init container, so no DAG processor runs and the UI shows it as
  unhealthy. Airflow's deferred-task
  process and its metrics emitter are off.
- **DAGs are baked into the built image**, so a DAG change is reviewed and tested, and rolls the pods
  by moving the content tag.
- **Authelia two_factor is in front, and Airflow's simple auth manager makes every user an admin.**
  The fences admit only the pods that call each port.
- **One Postgres holds two databases**, `airflow` and `warehouse`. Grafana reads the warehouse as a
  SELECT-only role.
- **No task pod holds a Kubernetes token.** Every one runs as `airflow-task`, which mounts no token
  and has no grant (`k8s/roles/airflow/builder.py:rbac`).
- **Nothing prunes the metadata database.** The claim that holds both databases grew by about 1 MB a
  day in the 20 days to 2026-12-24, and held 118 MB of its 5 GiB. At that rate it fills in about 14
  years. The operator ruled out a monthly `airflow db clean` job on 2026-12-23. The `PVCFull` alert
  (`k8s/roles/observability/files/rules/storage.yaml`) reopens the question.
- **The claim is backed up daily to R2.** Airflow is not home-critical, so its entry declares the
  claim in `r2_backup_claims`. The warehouse is the only copy of the history its sources have
  dropped.
- **The DAG reads the backfill window from the source.** Prometheus deletes whole blocks, and its
  size cap can delete one early, so each run reads
  `prometheus_tsdb_lowest_timestamp_seconds`.

## Risks

- **Losing the claim erases history the sources no longer hold.** The daily R2 backup bounds the loss
  to one day, which backfill restores.
- **A DAG outage longer than a source's retention loses days.** The quality check fails on a gap, and
  the scheduler's alert rule pages on a dead scheduler.
- **Task logs live in `loki-homelab`, not in an object store.** Each task pod writes its log to
  stdout and lingers 15 seconds after the task, so Alloy reads the file before the scheduler deletes
  the pod. Task state still comes from Airflow, and its log view holds no task log. A task
  instance's page in Airflow has a
  `Logs in Grafana` button, under *Details* in *Extra Links*, that opens the attempt's lines.
- **Airflow upgrades are schema migrations.** The base image is pinned by digest with
  `k8s_autodeploy: false`, and the scheduler's init container migrates before anything else starts.

## Open work

Once the warehouse holds a few months of data: forecasting DAGs, an energy-cost model and weekly
reconciliation checks.
