# Airflow warehouse

Airflow 3 on daniel-server rolls short-retention sources up into a Postgres warehouse every
night, so Grafana can show trends over months instead of days. The nine slices of the
`Airflow homelab warehouse` milestone have shipped.
`k8s/roles/airflow/CLAUDE.md` describes the role as built, including the rules every DAG
follows. This page holds why the warehouse exists, the decisions behind it, and its risks.

## Why every history store forgets

| Source | Retention |
|---|---|
| Prometheus | 30d or 7GB, and the size cap binds first: 22 days on 2026-11-19 |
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
- **The claim is backed up daily to R2.** Airflow is not home-critical, so its entry
  declares the claim in `r2_backup_claims`. Scrutiny and Home Assistant discard daily data
  within a week, so a week-old restore would lose days nothing re-derives.
- **The backfill window is read from the source, not declared.** Prometheus' size cap moves
  its oldest day, so the DAG reads `prometheus_tsdb_lowest_timestamp_seconds` per run.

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
