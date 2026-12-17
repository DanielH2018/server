# Sports analytics

The sports analytics milestone loads public NFL and MLB data into the warehouse, so the
operator can learn data engineering and ML on it and build dashboards. This page holds the
plan's shared context and what each slice has built. The operator approved the plan on
2026-12-10.

## Goals

- Learn data engineering and ML, and build dashboards for fun.
- Cover the NFL and MLB: a historical backfill plus nightly updates, with no live in-game
  data.
- Use Python, dbt and SQL. Fantasy tooling is optional and comes last.

## Architecture

- Ingest is a set of Airflow DAGs on daniel-server, not daniel-box, which runs at about 91%
  CPU.
- Raw tables land in Postgres. dbt builds the marts. Grafana and notebooks read the marts.
- Bulk data sits on a claim under `no_backup_claims`, because every row can be downloaded
  again from its public source.
- Every page stays behind Authelia with no public route.

## Slice 1: NFL player-week stats

- **`nfl_player_week`** (`k8s/roles/airflow/files/dags/nfl_player_week.py`) loads
  `nfl.player_week` in the `warehouse` database: one row per season, season type, week and
  player, with passing, rushing and receiving counts and standard and PPR fantasy points.
  Slice 2 moves the table to the dedicated store.
- **The source is nflverse-data's `stats_player` release.** The DAG reads
  `stats_player_week_<season>.csv.gz` by its direct release-asset URL with no token, so it
  spends none of the GitHub API quota `github_daily_rollup` uses. The older `player_stats`
  release stopped at the 2024 season in May 2025.
- **A load replaces one season in one transaction.** nflverse rebuilds whole seasons when it
  corrects a stat, so the table's partition is the season
  (`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:replace_partition`).
- **A scheduled run reloads the current season at 11:00 UTC.** nflverse rebuilds at 05:30 UTC
  after a night of games and again at 10:00 UTC every day. The current season starts the
  Monday after the September kickoff, and the offseason reloads the season just finished
  (`k8s/roles/airflow/files/dags/homelab_warehouse/nfl_stats.py:current_season`).
- **The check records the run's own UTC day.** `warehouse_freshness` then finds yesterday's
  record at 06:00 UTC in season and out.
- **To backfill**, trigger the DAG in the Airflow UI with the `seasons` param set to a list,
  such as `[1999, 2000, 2001]`. Each season reloads whole, so a repeat is safe. The DAG has
  no `catchup`.
- **Grafana's "NFL season" board**
  (`k8s/roles/observability/files/dashboards/Sports/nfl-season.json`) plots a chosen
  player's weekly PPR points for a chosen season.

## Data sources and terms

- nflverse-data releases ship `.csv.gz` and `.parquet`. Play-by-play is about 22 MB of
  Parquet per season. A weekly player-stats file is about 1 MB gzipped per season.
- `nfl_data_py` was archived on 2025-09-25. Its successor, `nflreadpy`, is marked
  experimental, so pin its version.
- FTN charting is CC-BY-SA 4.0 and must carry the credit line "FTN Data via nflverse." The
  play-by-play licence is unverified.
- MLB Advanced Media owns the Statcast and MLB Stats API data. Its terms allow individual,
  non-commercial, non-bulk use, and the exact text is unverified.
- Lahman (SABR) is free to download, and its formal licence is unverified.
- Retrosheet requires its attribution notice. The Chadwick register is ODC-By.

## Open decisions

| # | Decision | Recommendation | Needed by |
|---|---|---|---|
| D1 | Store for bulk data | A dedicated Postgres on a no-backup claim | Slice 2 |
| D2 | How code that needs more than the stdlib runs | A `sports` image built FROM the Airflow image, with dbt in its own venv, chosen per task by `executor_config`; this needs no new RBAC, while a KubernetesPodOperator would need a pod-create grant | Slice 3 |
| D3 | A BI tool beyond Grafana | None until slice 4 shows a gap; Metabase if one appears | After slice 4 |
| D4 | How far back to backfill NFL play-by-play | 1999 onward | Slice 2 |
| D5 | How far back to backfill Statcast | The last three seasons, pulled slowly | Slice 8 |
| D6 | Where notebooks live | Git | Slice 5 |
| D7 | A separate repo for the analytics code | Start in this repo | Slice 3 |

D1 needs the size of `nfl.player_week` once the 1999-2026 backfill has run.

## See also

- `docs/services/airflow-warehouse.md`, the warehouse and the catalogue of its DAGs.
- `k8s/roles/airflow/CLAUDE.md`, the rules every DAG follows.
