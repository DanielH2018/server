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
| Home Assistant recorder | 7 days (`purge_keep_days` in its `configuration.yaml`) |
| GitHub PRs and CI runs | kept by GitHub, but costly to query live |
| Traefik and CrowdSec counters | Prometheus, as above |
| Pi-hole query DB | FTL default 91 days; the pihole role sets no `database.maxDBdays` |

## The DAGs

Grafana's "Homelab history" board
(`k8s/roles/observability/files/dashboards/Infrastructure/homelab-history.json`) reads the DAGs'
tables through the `Warehouse` datasource. `warehouse_freshness` runs each morning and pages through
Healthchecks.io when a DAG did not pass yesterday.

- **`prom_daily_rollup`** loads `prom.ups_energy_daily` and `prom.cpu_temp_daily`, whose columns are
  shaped to their one metric.
- **`prom_series_rollup`** loads `prom.series_daily`: one row per day, metric and key, with the day's
  min, mean, max and p95. Each metric is a `Rollup` row in
  `k8s/roles/airflow/files/dags/homelab_warehouse/prom_series.py:ROLLUPS`, which also sets what its
  `check` holds it to. A new Prometheus metric is a new row there and needs no DDL. An hour-long gap
  fails the day only for a key the metric's `expected` names, so a host that joins mid-day loads its
  partial row and passes. `daniel-pi5` is not expected, so its gaps show only in `max_gap_s`.
- **The volume rows are filesystem usage of mounted claims**, from kubelet, not Longhorn's
  `actualSize` ([Longhorn for Cluster Storage](../adr/0006-longhorn-for-cluster-storage.md)).
  Kubelet reports only a claim that a running pod mounts, so a CronJob's claim has real gaps. The
  `volume_*` metrics check a floor on the row count and no gap.
- **`ha_daily_rollup`** loads `ha.sensor_daily`, one row per day and declared sensor in
  `k8s/roles/airflow/files/dags/homelab_warehouse/ha_rollup.py:SENSORS`. Home Assistant writes a
  state when it changes, so the mean is weighted by how long each value held, and time spent
  `unavailable` or `unknown` counts as a gap. Home Assistant records nothing while it is off, so a
  stretch over
  `k8s/roles/airflow/files/dags/homelab_warehouse/ha_rollup.py:MAX_SILENCE_S` in which no sensor
  changed is a gap for every sensor. The DAG's `catchup` reaches back six days, so a DAG
  outage longer than that loses days for good. A sensor out for more than four hours fails the day,
  with one exception: when every sensor that shares an `offline_detector` is out, the whole device
  is offline and Home Assistant alerts on it, so `check` logs the outage and passes.
  `k8s/roles/airflow/tests/test_ha_rollup.py::test_the_backfill_window_matches_the_recorders_purge_setting`
  holds the window to Home Assistant's setting. Task pods reach Home Assistant through its
  `netpol_from` entry in `k8s/services.yml`. Only `load` holds `airflow_ha_token`, through its
  `executor_config`.
- **`claude_usage_rollup`** loads `claude.usage_daily`: spend, tokens, sessions, active time, lines,
  commits and PRs, summed by node, entrypoint, model and type, so no session id or account reaches
  the warehouse. Claude Code exports one cumulative counter per session, so
  `k8s/roles/airflow/files/dags/homelab_warehouse/claude_usage.py:usage_rows` counts each session's
  rise from its last value before the day. It never uses PromQL's `increase()`, which drops every
  new session's first export. The series merge `without (instance)`, because a restarted collector
  re-exports each live session under a new `instance`. The baseline looks back eight days, past the
  collector's 168h `metric_expiration`. A day loads only once Prometheus holds those eight days, so
  the DAG backfills about two weeks, not three.
- **`claude_decisions_rollup`** loads `claude.decision_daily` and `claude.tool_result_daily` from
  observability's Loki, which its task pods reach through netpol-baseline's `loki-callers`. The CLI
  and the SDK report as `claude-code` and the desktop app as `claude-code-desktop`, and every query
  selects both. LogQL metric queries give exact counts. The DAG classifies each `user_*` decision
  from its session's raw events as `prompted`, `machine`, `remembered` or `unresolved`, and a
  `config` or `hook` decision is a `rule` or `hook`. The load refuses a day where the classified
  decisions do not add up to the counts, and halves any raw page that comes back full. The rules and
  their thresholds are in
  `k8s/roles/airflow/files/dags/homelab_warehouse/claude_decisions.py:classify`.
  `k8s/roles/airflow/tests/test_claude_decisions.py::test_the_backfill_window_stays_a_day_inside_lokis_retention`
  holds `LOKI_KEEP_DAYS` to `observability_loki_retention`. The query keeps only the fields the
  classification reads, so no command, prompt or session id leaves Loki.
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
- **`dns_daily_rollup`** loads `dns.counts_daily` from both Pi-hole instances' query databases, which
  keep 91 days. It holds each day's total, blocked and client counts, every client's queries,
  permitted and blocked summed, and the top
  `k8s/roles/airflow/files/dags/homelab_warehouse/dns_history.py:TOP_DOMAINS` permitted and blocked
  domains, per instance. Task pods reach the API through netpol-baseline's `pihole` fence. Pi-hole
  v6 has no read-only credential, so only the `load` task holds the admin password, read from
  `pihole-env` by its `executor_config`. It logs out every session it opens, because Pi-hole caps
  open sessions.
- **`github_daily_rollup`** loads `github.counts_daily`: merged PRs per author with their time to
  merge, Actions runs per workflow and conclusion with their run time, and findings issues opened
  and closed. The Actions API returns at most 1,000 runs for one filtered query, so the DAG reads
  runs an hour at a time and halves a fuller window. Every token of one user shares one quota, so it
  runs one day at a time at 02:00, and `load` raises to retry later when fewer than
  `k8s/roles/airflow/files/dags/homelab_warehouse/github_history.py:MIN_REMAINING` calls are left.
  Only `load` holds `airflow_github_token`, through its `executor_config`.
- **`nfl_player_week`, `nfl_pbp`, `sports_dbt` and `nfl_win_probability` work in the sports-db store,
  not the warehouse.** The first two write NFL stats from nflverse into sports-db's `sports`
  database, and replace a whole season per load rather than a day. `sports_dbt` builds the NFL dbt
  marts after `nfl_pbp` loads. `nfl_win_probability` refits the pre-game win-probability model
  after `nfl_pbp` loads and replaces `nfl_model.predictions` whole. Each `check` records its pass in
  this warehouse's `meta.check_log`, so `warehouse_freshness` watches them too.
  [Sports analytics](sports-analytics.md) says what each DAG loads.

## Decisions

- **Manifests come from the role's own `builder.py`, not the Helm chart.** No role uses Helm, and
  Flux applies only rendered output.
- **KubernetesExecutor.** No idle workers, and no Redis or Celery.
- **Four components:** api-server, scheduler, dag-processor and Postgres. Airflow's deferred-task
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
  claim in `r2_backup_claims`. Home Assistant discards its data within a week, so a week-old restore
  would lose days that nothing can derive again.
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
  the pod. Task state still comes from Airflow. A task instance's page in Airflow has a
  `Logs in Grafana` button, under *Details* in *Extra Links*, that opens the attempt's lines.
- **Airflow upgrades are schema migrations.** The base image is pinned by digest with
  `k8s_autodeploy: false`, and the scheduler's init container migrates before anything else starts.

## Open work

Once the warehouse holds a few months of data: forecasting DAGs, an energy-cost model and weekly
reconciliation checks.
