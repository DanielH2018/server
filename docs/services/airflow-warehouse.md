# Airflow warehouse

Airflow 3 on daniel-server rolls short-retention sources up into a Postgres warehouse every
night, so Grafana can show trends over months instead of days. The nine slices of the
`Airflow homelab warehouse` milestone have shipped.
`k8s/roles/airflow/CLAUDE.md` describes the role as built, including the rules every DAG
follows. This page holds why the warehouse exists, the decisions behind it, and its risks.

## Why every history store forgets

| Source | Retention |
|---|---|
| Prometheus | 30d, with an 11GB size cap as the safety net |
| Claude Code OTEL telemetry | ~30d |
| Home Assistant recorder | 7 days (`configuration.yaml:145`) |
| Scrutiny SMART history | daily for about six days, then sparser; on `scrutiny-influxdb-data`, which is not backed up |
| GitHub PRs and CI runs | kept by GitHub, but costly to query live |
| Traefik and CrowdSec counters | Prometheus, as above |
| Longhorn's backup log | `loki-homelab`, 31 days |
| Pi-hole query DB | FTL default 91 days; the pihole role sets no `database.maxDBdays` |

## Decisions

- **Hand-written Jinja manifests, not the Helm chart.** No role uses Helm, and Flux applies
  only rendered output.
- **KubernetesExecutor.** No idle workers, and no Redis or Celery.
- **Four components:** api-server, scheduler, dag-processor and Postgres. Airflow's
  deferred-task process and its metrics emitter are off.
- **DAGs are baked into the built image**, so a DAG change is reviewed, tested, and rolls the
  pods by moving the content tag.
- **Authelia two_factor in front, and Airflow's simple auth manager makes every user an
  admin.** The fences admit only the pods that call each port.
- **One Postgres, two databases**, `airflow` and `warehouse`. Grafana reads the warehouse as a
  SELECT-only role.
- **The metadata database keeps 90 days.** The monthly `airflow-db-clean` CronJob runs
  `airflow db clean --skip-archive` on the `airflow` database, so its run, task-instance,
  `xcom` and `log` tables stop growing. The `warehouse` database is never pruned.
- **The claim is backed up daily to R2.** Airflow is not home-critical, so its entry
  declares the claim in `r2_backup_claims`. Scrutiny and Home Assistant discard daily data
  within a week, so a week-old restore would lose days nothing re-derives.
- **The backfill window is read from the source, not declared.** Prometheus deletes whole
  blocks, and its size cap can delete one early, so the DAG reads
  `prometheus_tsdb_lowest_timestamp_seconds` per run.

## The DAGs

- **`prom_daily_rollup`** loads `prom.ups_energy_daily` and `prom.cpu_temp_daily`, whose
  columns are shaped to their one metric.
- **`prom_series_rollup`** loads `prom.series_daily`, one row per day, metric and key, with the
  day's min, mean, max and p95. Each metric is a `Rollup` row in
  `k8s/roles/airflow/files/dags/homelab_warehouse/prom_series.py:ROLLUPS`, which also sets
  what its `check` holds it to. A new Prometheus metric is a new row there and needs no DDL.
- **The volume rows are filesystem usage of mounted claims**, from kubelet, not Longhorn's
  `actualSize` (ADR 0006). Kubelet reports only a claim a running pod mounts, so a CronJob's
  claim gaps legitimately: the `volume_*` metrics check a floor on the row count and no gap.
- **`ha_daily_rollup`** loads `ha.sensor_daily`, one row per day and declared sensor in
  `k8s/roles/airflow/files/dags/homelab_warehouse/ha_rollup.py:SENSORS`. HA writes a state when
  it changes, so the mean is weighted by how long each value held, and time spent
  `unavailable` or `unknown` stands in for a gap. The recorder keeps seven days
  (`purge_keep_days`), so this DAG's `catchup` reaches back six, and an outage of the DAG longer
  than that loses days for good.
  `k8s/roles/airflow/tests/test_ha_rollup.py::test_the_backfill_window_matches_the_recorders_purge_setting`
  holds the window to HA's setting. Task pods reach HA through home-assistant's `netpol_from`
  entry in `k8s/services.yml`. Only `load` holds `airflow_ha_token`, through its
  `executor_config`.
- **`claude_usage_rollup`** loads `claude.usage_daily`: spend, tokens, sessions, active time,
  lines, commits and PRs, summed by node, entrypoint, model and type, so no session id or
  account reaches the warehouse. Claude Code exports one cumulative counter per session, so
  `k8s/roles/airflow/files/dags/homelab_warehouse/claude_usage.py:usage_rows` counts each
  session's rise from its last value before the day, never PromQL's `increase()`, which drops
  every new session's first export. The series merge `without (instance)`, because a
  restarted collector re-exports each live session under a new `instance`, and the baseline
  looks back eight days, past the collector's 168h `metric_expiration`. A day loads only
  once Prometheus holds those eight days, so the DAG backfills about two weeks, not three.
- **`claude_decisions_rollup`** loads `claude.decision_daily` and `claude.tool_result_daily`
  from observability's Loki, which its task pods reach through netpol-baseline's
  `loki-callers`. The CLI and the SDK report as `claude-code` and the desktop app as
  `claude-code-desktop`, and every query selects both. LogQL metric queries give exact
  counts; each `user_*` decision is classified from its session's raw events as `prompted`,
  `machine`, `remembered` or `unresolved`, and a `config` or `hook` decision is a `rule` or
  `hook`. The load refuses a
  day where the classified decisions do not add up to the counts, and halves any raw page
  that comes back full. The rules and their measured thresholds are in
  `k8s/roles/airflow/files/dags/homelab_warehouse/claude_decisions.py:classify`.
  `k8s/roles/airflow/tests/test_claude_decisions.py::test_the_backfill_window_stays_a_day_inside_lokis_retention`
  holds `LOKI_KEEP_DAYS` to `observability_loki_retention`. The query keeps only the fields
  the classification reads, so no command, prompt or session id leaves Loki.
- **`edge_daily_rollup`** loads `edge.counts_daily`: Traefik's requests per entrypoint and
  per route by status code, CrowdSec's scenario overflows, AppSec requests and blocks and the
  bouncer's LAPI requests, and the day's highest active-decision count per origin. Each counter
  series counts its rise from its last value in the day before, and a drop counts as a
  restart (`k8s/roles/airflow/files/dags/homelab_warehouse/prom_rollup.py:series_increase`).
  Every label stays in the series' identity: the CrowdSec agent runs inside the Traefik pod,
  so each Traefik restart starts its counters under a new `instance`. The step is one minute,
  because a restart loses the rise between the last sample before it and the reset.
  `check` fails a day with fewer than
  `k8s/roles/airflow/files/dags/homelab_warehouse/edge_counts.py:MIN_DAILY_REQUESTS` Traefik
  requests or no bouncer requests, since both run all day.
- **`backup_spend_rollup`** loads `longhorn.backup_daily`: per volume and day, the backups
  Longhorn ran, the blocks each walked and the blocks it uploaded. Each walked block is one
  HeadObject, so `class_b` is the backup's Class B transaction count. The lines come from
  `loki-homelab`, which task pods reach through netpol-baseline's `loki-homelab` fence, and the
  `catchup` reaches back 30 days. A volume's claim and backup target come from its Longhorn
  Volume object, read when the day loads, so a volume moved between tiers counts wholly
  under its new target. B2's target is named `default`.
- **`smart_daily_rollup`** loads `smart.attribute_daily`, one row per day, disk and SMART
  attribute, from Scrutiny by ClusterIP through the `scrutiny` entry's `netpol_from` entry. Scrutiny keeps a
  reading for each day only for about the last
  `k8s/roles/airflow/files/dags/homelab_warehouse/smart_history.py:DAILY_DAYS` days, then
  points days apart, then one a month. Scrutiny stamps a reading with the end of its one-day
  window, so a reading stamped midnight belongs to the day that ended then. A day older than
  the daily window is skipped, because the sparse points lie two or more days after their
  readings, and a skipped day keeps the rows it has. The collector reads each disk at 00:00
  UTC, so a day's row is the disk's state as that day starts, and the day's writes are the
  next row minus this one.
- **`dns_daily_rollup`** loads `dns.counts_daily` from both Pi-hole instances' query
  databases, which keep 91 days: each day's total, blocked and client counts, every client's
  queries, permitted and blocked summed, and the top
  `k8s/roles/airflow/files/dags/homelab_warehouse/dns_history.py:TOP_DOMAINS` permitted and
  blocked domains, per instance. Task pods reach the API through netpol-baseline's `pihole`
  fence. Pi-hole v6 has no read-only credential, so only the `load` task holds the admin
  password, read from `pihole-env` by its `executor_config`, and every session it opens is
  logged out, because Pi-hole caps open sessions.
- **`github_daily_rollup`** loads `github.counts_daily`: merged PRs per author with their
  time to merge, Actions runs per workflow and conclusion with their run time, and findings
  issues opened and closed. The Actions API returns at most 1,000 runs for one filtered
  query, so runs are read an hour at a time and a fuller window is halved. Every token of one
  user shares one quota, so the DAG runs one day at a time at 02:00, and `load` raises to retry
  later when fewer than
  `k8s/roles/airflow/files/dags/homelab_warehouse/github_history.py:MIN_REMAINING` calls are
  left. Only `load` holds `airflow_github_token`, through its `executor_config`.
- **`nfl_player_week`, `nfl_pbp`, `sports_dbt` and
  `nfl_win_probability` work in the sports-db store, not the warehouse.** The first two
  write NFL stats from nflverse into sports-db's `sports` database, and replace a whole
  season per load rather than a day.
  `sports_dbt` builds the NFL dbt marts after both NFL DAGs have loaded.
  `nfl_win_probability` refits the pre-game win-probability model after `nfl_pbp` loads and
  replaces `nfl_model.predictions` whole. Each `check` records its pass in this warehouse's
  `meta.check_log`, so `warehouse_freshness` watches them beside the warehouse DAGs.
  `docs/services/sports-analytics.md` holds the sports milestone and what each DAG loads.
- **Only `backup_spend_rollup`'s `load` task holds a Kubernetes token.** Its
  `executor_config` runs it as `airflow-longhorn-reader`, whose one grant is `list` on
  Longhorn volumes (`k8s/roles/airflow/builder.py:rbac`). Every other task pod runs as
  `airflow-task`, which mounts no token.
- **Grafana's "Homelab history" board**
  (`k8s/roles/observability/files/dashboards/Infrastructure/homelab-history.json`) reads every
  DAG's tables through the `Warehouse` datasource.

## Open work

Later, once the warehouse holds a few months: forecasting DAGs, an energy-cost model, and
weekly reconciliation checks.

## Risks

- **Losing the claim erases history the sources no longer hold.** The daily R2 backup bounds
  the loss to one day, which backfill restores.
- **A DAG outage longer than a source's retention loses days.** The quality check fails on a
  gap, and the scheduler's alert rule pages on a dead scheduler.
- **Task logs live in `loki-homelab`, not in an object store.** Each task pod writes its log
  to stdout and lingers 15 seconds after the task, so Alloy reads the file before the
  scheduler deletes the pod. Task state is still read from Airflow.
  `k8s/roles/airflow/CLAUDE.md` has the query that reads one task's log.
- **Airflow upgrades are schema migrations.** The base is pinned by digest with
  `k8s_autodeploy: false`, and the scheduler's init container migrates before anything else
  starts.
