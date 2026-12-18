# Sports analytics

The sports analytics milestone loads public NFL and MLB data into the warehouse, so the
operator can learn data engineering and ML on it and build dashboards. This page holds the
plan's shared context and what each slice has built. The operator approved the plan on
2026-12-10.

## Goals

- Learn data engineering and ML, and build dashboards for fun.
- Cover the NFL: a historical backfill plus nightly updates, with no live in-game
  data. The operator dropped MLB from the plan on 2026-12-18 ("drop the MLB stats from the
  plan entirely"), and slices 8 and 9 are closed.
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
  `nfl.player_week`: one row per season, season type, week and player, with passing,
  rushing and receiving counts and standard and PPR fantasy points. Slice 2 moved the table
  from the `warehouse` database to sports-db's `sports` database.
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
- **A scheduled run also backfills.** After the current season it loads every
  season from 1999 that the store lacks, newest first
  (`k8s/roles/airflow/files/dags/homelab_warehouse/nfl_stats.py:seasons_to_load`), so one
  scheduled run fills an empty store. To reload chosen seasons, trigger the DAG in the Airflow UI with
  the `seasons` param set to a list, such as `[1999, 2000, 2001]`. Each season reloads
  whole, so a repeat is safe. The DAG has no `catchup`.
- **Grafana's "NFL season" board**
  (`k8s/roles/observability/files/dashboards/Sports/nfl-season.json`) gained its first panel
  here: a chosen player's weekly PPR points for a chosen season. Slice 4 built out the rest.

## Slice 2: NFL play-by-play and the dedicated store

Slice 2 lands as three PRs, in this order. It is done when a Grafana panel shows team EPA
per play by week for 2026, read from the new store.

1. **PR A, the store.** The `sports-db` role (`k8s/roles/sports-db/`) runs Postgres on
   daniel-server, on the `sports-db-data` claim under `no_backup_claims`, with the reason
   `re-derives from nflverse and Savant`. Its init script creates one `sports` database
   owned by `sports_writer`, and a read-only `sports_reader`. The role's own fence,
   `sports-db-callers`, admits `airflow-task` and observability's Grafana to 5432. The
   role's `CLAUDE.md` holds the caller census and the claim's sizing. The Postgres shape
   is `scripts/renderer/builders/postgres.py:manifests`, which airflow's warehouse shares.
   The role's three passwords reach the render through `secrets/cluster-vars.source`,
   which only the operator's `cluster_vars.py write` fills, because it decrypts
   ([#12545](https://github.com/DanielH2018/server/issues/12545)).
2. **PR B, the datasource**
   ([#12546](https://github.com/DanielH2018/server/issues/12546)). The observability role
   declares a read-only "Sports" Grafana datasource, uid `sports`, in
   `k8s/roles/observability/templates/config/grafana-sports-datasource.yaml.j2`. It logs in
   to the `sports` database as `sports_reader`. Grafana has no egress fence, so the
   `sports-db-callers` fence is the only policy on the path. A panel reads the store with
   `"datasource": {"type": "grafana-postgresql-datasource", "uid": "sports"}`.
3. **PR C, the load**
   ([#12547](https://github.com/DanielH2018/server/issues/12547)). The `nfl_pbp` DAG loads
   play-by-play, schedules and rosters, one season per transaction, from 1999 onward (D4).
   `nfl.player_week` moves into the store, and `nfl_player_week` switches its connection,
   because dbt cannot join across Postgres databases. The airflow role's task pod template
   gains the store's connection as `AIRFLOW_CONN_SPORTS`.

B and C land after A, because each connects to the Service and the roles that A creates. A
role that declares `depends_on: [sports-db]` must land after A in any case: the render-diff
gate refuses a PR that both adds a `dependsOn` edge onto a tag and changes that tag's render.

### What `nfl_pbp` loads

- **Three tables, whose season is replaced in one transaction**
  (`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:replace_partitions`), so a
  failed download leaves the season as it was. `nfl.game` holds one row per game
  from nflverse-data's `schedules` release, whose one `games.csv.gz` covers every season.
  `nfl.roster` holds one row per player and team from the `rosters` release's
  `roster_<season>.csv.gz`. It has no key, because a season roster names some players twice
  and some with no `gsis_id`. `nfl.play` holds one row per play from the `pbp` release's
  `play_by_play_<season>.csv.gz`, keyed by game and play.
- **Each table keeps a typed subset of its file.** A play-by-play row has 372 columns, and
  `nfl.play` keeps the game state, the outcome, the main players and nflverse's model values
  (EP, EPA, WP, CPOE). `k8s/roles/airflow/files/dags/homelab_warehouse/nfl_plays.py:PLAY`
  lists them. To add a column, add it to its table there, run `ALTER TABLE` in the store, and
  reload every season with the `seasons` param.
- **A season counts as loaded once `nfl.play` holds it.** The play-by-play loads last, so a
  scheduled run backfills every season `nfl.play` lacks, as `nfl_player_week` does.
- **Its tasks run with a 1Gi memory limit**, through their `executor_config`
  (`k8s/roles/airflow/files/dags/nfl_pbp.py:ONE_SEASON_OF_PLAYS`). A task pod idles at about
  250 MiB, and reading one season of plays back holds about 250 MiB more. The load writes
  each table before it downloads the next
  (`k8s/roles/airflow/files/dags/homelab_warehouse/nfl_plays.py:season_tables`). Every season
  from 1999 to 2026 parsed and passed the check on 2026-12-18.
- **It runs at 11:15 UTC**, after `nfl_player_week`. nflverse rebuilds play-by-play beside
  the player stats it derives them from, and on 2026-12-18 the schedule file's newest upload
  was at 02:05 UTC.
- **Grafana's "NFL season" board reads the store.** Its "Team EPA per play by week" panel
  lists each offence's mean EPA per pass or run play in each week of the chosen season, and
  credits nflverse, because play-by-play is CC BY 4.0.

### Freshness: the store's DAGs record their check in the warehouse

`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:check_day` reads a season back
from the store, and its `record_in` connection records the pass in the warehouse's
`meta.check_log`, which `warehouse_freshness` reads. The choice is
`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:DECIDED: a sports DAG records its pass in the warehouse`.
The ledger stays on the backed-up warehouse when the store's volume is lost. A store outage
fails each sports DAG's check, so the `/fail` ping names those DAGs, where a freshness DAG
that read the store would fail itself and leave Healthchecks.io to alert on silence.

### After PR C deploys

The warehouse still holds slice 1's copy of `nfl.player_week`, which nothing reads. The
operator drops it with `DROP TABLE nfl.player_week` in the `warehouse` database once the
store's copy holds every season: `SELECT count(DISTINCT season) FROM nfl.player_week`
in the store reads 28. One scheduled run fills an empty store.

## Slice 3: the dbt project and the sports image

Slice 3 is done when the dbt run's tests pass in the nightly DAG, and the slice 2 panel reads
from a mart rather than from raw SQL.

- **The `sports` image (D2).** The airflow role builds it from
  `k8s/roles/airflow/templates/Dockerfile-sports.j2`. It includes Airflow's Dockerfile, so it
  bakes the same DAGs, and adds `polars`, `nflreadpy` and dbt. dbt-core and dbt-postgres sit in
  their own venv at `/opt/dbt`, so their pins never move Airflow's. `polars` and `nflreadpy` go
  into Airflow's environment with every package already there held at its version. A task
  selects the image through its `executor_config`, which reads the ref from the
  `SPORTS_IMAGE` env. `k8s/roles/airflow/CLAUDE.md` has the mechanics.
- **The dbt project is `k8s/roles/airflow/files/dbt/` (D7).** The issue named a
  `sports-analytics` role, but the airflow role owns the build that bakes the project, and a
  directory under `k8s/roles/` is a role to every census. The project can move into its own
  role when a later slice gives it a workload.
- **Staging views in `nfl_staging`.** `stg_nfl__plays` names each play's offence and defence,
  turns the 0/1 flags into booleans, and counts a scrambling quarterback as the passer, as
  nflfastR does. `stg_nfl__player_weeks` reads blank counts as zeros. It keeps the few rows
  nflverse gives no team, such as one 1999 week of Steve Bono's, and `player_week_usage`
  leaves them out, because a share needs a team.
- **Mart tables in `nfl_mart`.** `team_week_epa` holds each team's offensive and defensive
  plays and EPA per week. `qb_week` holds each passer's pass plays, QB EPA per pass play and mean
  CPOE. `player_week_usage` holds each player's target share and carry share of the team.
- **dbt's tests** check the staging and mart keys for uniqueness and nulls, the season type,
  and that every usage share lies between 0 and 1. A scratch `dbt build` over the 1999, 2017
  and 2025 seasons passed every test on 2026-12-18.
- **The reader can read the marts.** The project's `on-run-end` hook grants
  `sports_reader` USAGE on each schema the run built. The store's default privileges already
  give it SELECT on every table and view `sports_writer` creates.
- **The `sports_dbt` DAG** (`k8s/roles/airflow/files/dags/sports_dbt.py`) runs `dbt build` over the NFL models
  once both `nfl_player_week` and `nfl_pbp` have loaded since its last run. Its `check` reads
  the current season back from `nfl_mart.team_week_epa` and records the pass in the
  warehouse, so `warehouse_freshness` names it when a night's build fails.
- **The "Team EPA per play by week" panel reads `nfl_mart.team_week_epa`.** Its season
  column divides the summed EPA by the summed plays, so it shows the same values the raw
  query did.

## Slice 4: the "NFL season" board

Slice 4 is done when the operator has used the board for one weekend of games.

- **The board reads the slice 3 marts for one chosen season.** The `season` variable picks
  the season, and the `player` variable picks a player in it.
- **"Marts last built" reads the warehouse, not the store.** It shows the hours since
  `sports_dbt` last recorded a passed check in `meta.check_log`, through the "Warehouse"
  datasource. The stat turns red at 27 hours. The loads run at 11:00 and 11:15 UTC every day,
  in season and out, and the three hours past one day cover the loads and their retries.
- **"Team EPA tiers" is an XY chart over the regular season.** Offensive EPA per play runs
  across and the negated defensive EPA per play runs up, so the best teams sit top right.
  Each value is summed EPA over summed plays from `nfl_mart.team_week_epa`.
- **"QB leaderboard" ranks passers by QB EPA per pass play** from `nfl_mart.qb_week`. A
  passer qualifies with 10 pass plays per week the regular season has played. CPOE is
  weighted by the throws nflverse scores.
- **"Weekly target and carry share"** plots the chosen player's shares by week from
  `nfl_mart.player_week_usage`.
- **A QB's name in the leaderboard links to the same board** with the `player` variable set
  to that passer, so one click shows the QB's weekly trend.
- **"Marts last built" reads red "never built"** when `meta.check_log` holds no pass for
  `sports_dbt`.
- **D3: the gap Grafana leaves.** The XY chart cannot label a point with its team, so the
  tooltip names it. That gap does not need a BI tool. Metabase is the candidate if a gap
  does.

## Slice 5: the notebook environment

Slice 5 is done when a notebook opens from a browser and plots a mart with `polars`.

- **The `jupyterlab` role** (`k8s/roles/jupyterlab/`) runs JupyterLab, preferring
  daniel-server, at `jupyter.local.<domain>` behind Authelia two_factor. It has no public
  route. After Authelia's login, Jupyter asks for its own token, which the pod makes once and
  keeps on its claim. The role's `CLAUDE.md` says how to read it.
- **Notebooks live in Git (D6).** A notebook worth keeping is a file under
  `k8s/roles/jupyterlab/files/notebooks/`, which the image holds read-only at
  `/home/notebook/git`. Scratch work goes on the `jupyterlab-work` claim at
  `/home/notebook/work`, backed up weekly to B2, because scratch work cannot be re-derived.
  To keep a scratch notebook, download it and commit it under `files/notebooks/`.
- **A notebook reads the store as `sports_reader`**, the read-only role Grafana's "Sports"
  datasource reads with. The role reads the raw schemas as well as the marts. The pod's
  `PG*` environment names the store, so `psycopg.connect()` needs no arguments, and
  `sports-db-callers` admits the pod.
- **A notebook and a DAG import the same `polars` and `nflreadpy`.** Both the `sports` task image
  and the `jupyterlab` image include `k8s/templates/Dockerfile-sports-python.j2`. A role's defaults see
  only the images the role builds, so the `jupyterlab` role builds its own image on the slim Python base,
  with JupyterLab, Altair for the `polars` `DataFrame.plot`, and `psycopg`.
- **`team_epa.ipynb`** reads each team's regular season from `nfl_mart.team_week_epa` with
  `polars`, plots offensive against defensive EPA per play, and credits nflverse.

## Slice 6: a pre-game NFL win-probability model

Slice 6 is done when a panel shows this week's predictions beside last week's outcomes, with
a calibration or error stat. The operator chose NFL win probability on 2026-12-18
([#11739](https://github.com/DanielH2018/server/issues/11739)).

- **The model predicts the home team's chance of winning before kickoff.** It is a logistic
  regression on the home spread and the two teams' rest difference, from `nfl.game`
  (`k8s/roles/airflow/files/dags/homelab_warehouse/win_probability.py`). A pre-game model,
  not an in-play one, because the board shows games not yet played, which have no plays.
- **Every season is held out.** Each season is predicted by a model fit only on the loaded
  seasons before it, once
  `k8s/roles/airflow/files/dags/homelab_warehouse/win_probability.py:MIN_TRAINING_SEASONS`
  earlier seasons hold a decided game. The current season is predicted from the seasons
  before it, so last week's prediction is the one the model made before the game. The
  loaded seasons are read live, so the predicted range grows as the backfill fills the
  store.
- **nflverse's own win probability is the yardstick.** Each prediction row carries
  nflverse's `wp` and `vegas_wp` at the game's first play, turned to the home team's side.
  `vegas_wp` uses the spread, as this model does, and `wp` does not.
- **The `nfl_win_probability` DAG** (`k8s/roles/airflow/files/dags/nfl_win_probability.py`)
  runs after each `nfl_pbp` load. `predict` refits every season and replaces
  `nfl_model.predictions` whole in one transaction. The fit is a few thousand games over
  three features, so it runs in the stdlib on the Airflow image in about two seconds. The
  DAG refits each night rather than reading coefficients from Git, so no stored constant
  goes stale as seasons load. `check` fails on an empty table, a probability outside 0-1,
  or a season scored worse than a coin flip over 100 or more decided games. It needs no
  upcoming game, so it passes in the offseason.
- **`win_probability.ipynb`** (`k8s/roles/jupyterlab/files/notebooks/`) fits the same model.
  The `jupyterlab` image holds `win_probability.py` beside the notebooks, so the notebook
  imports the code the DAG runs. It prints the coefficients, scores each held-out season
  against `wp` and `vegas_wp`, and plots the calibration by tenth of predicted probability.
- **Three panels on the "NFL season" board.** "Win probability: this week" lists the next
  week with an unplayed game. "Win probability: last week's results" lists the week before
  it beside each score and nflverse's `vegas_wp`. "Brier score, season" scores the chosen
  season's decided games for the model, `vegas_wp` and `wp`.

## Slice 7: the Lahman database and the Chadwick register

Slice 7 is done when a Grafana panel plots a career trajectory for a player picked from a
variable.

- **The `baseball_history` DAG** (`k8s/roles/airflow/files/dags/baseball_history.py`) runs
  daily at 10:30 UTC. `load_lahman` loads `lahman.people`, `lahman.teams`, `lahman.batting`
  and `lahman.pitching`, every season from 1871. `load_register` loads `chadwick.people`,
  the register's people who hold an MLBAM, Retrosheet, Baseball-Reference or FanGraphs ID:
  about 139,000 of its 528,000 rows. The other Lahman files, such as fielding and awards,
  are not loaded.
- **Each load replaces its tables whole, in one transaction**
  (`k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:replace_tables`). Each
  source publishes one snapshot, and a Lahman release can revise any season, so neither
  has a partition to replace. Both sources change rarely, and the DAG runs daily only so
  that `warehouse_freshness` sees its record for yesterday.
- **The Lahman files come from SABR's Box share.** Box serves a file by an ID that changes
  whenever SABR uploads the file again, so `load_lahman` reads each file's ID by its name
  from the share's two pages first
  (`k8s/roles/airflow/files/dags/homelab_warehouse/baseball_sources.py:lahman_file_ids`).
  `People.csv` and `Teams.csv` open with a byte-order mark, which the parse drops.
- **The 2027 restructure fails the load, by design.** A release that renames a field fails
  `load_lahman` with a `KeyError` naming it, and a share that drops a file fails with the
  list of files it holds. Either way the old snapshot stays loaded, and the freshness ping
  names `baseball_history` until the tables in
  `k8s/roles/airflow/files/dags/homelab_warehouse/baseball_sources.py:LAHMAN` match the
  new schema.
- **The check** reads back the teams, the Lahman people and the register
  (`k8s/roles/airflow/files/dags/homelab_warehouse/baseball_sources.py:quality_problems`).
  It fails on a season from 1871 with no teams, on a newest season more than two years old,
  and when fewer than 90% of Lahman people reach the register. On the 2025 release 96.6%
  did.
- **dbt models in `baseball_staging` and `baseball_mart`.** `stg_lahman__people` adds a
  display name and the debut season, and `stg_chadwick__people` names each ID for its
  source. The `player_ids` mart is the crosswalk: each Lahman person's MLBAM, Retrosheet,
  Baseball-Reference and FanGraphs IDs. It joins the register on the Lahman person's
  `bbrefID`, then on `retroID` when that finds no one. `batting_season` and
  `pitching_season` sum each player's stints into one row per season, with AVG, OBP and SLG,
  and ERA, WHIP and strikeouts per nine. dbt's tests check the keys, that each season row
  names a person in `player_ids`, and that AVG and OBP lie between 0 and 1. No scratch
  `dbt build` of these models has run against Postgres: the image build's `dbt parse` is
  their only check before the first nightly run.
- **`baseball_history` builds the baseball marts itself.** Its `build` task runs
  `dbt build --select tag:baseball` on the `sports` image after both loads, and `sports_dbt`
  runs `--exclude tag:baseball`
  (`k8s/roles/airflow/files/dags/homelab_warehouse/sports_marts.py:BASEBALL_BUILD`).
  `dbt build` exits non-zero when any node fails, so one invocation over both sports
  would let a baseball failure, such as a source table not yet created, fail `sports_dbt`
  and drop its freshness record though the NFL marts built. `dbt_project.yml` tags both
  `baseball` model directories, and the baseball sources carry no tests, because a source
  node takes no tag and the NFL build would still run them. A failed baseball build fails
  `baseball_history` before its `check`, so the freshness ping names that DAG.
- **Grafana's "Baseball career" board**
  (`k8s/roles/observability/files/dashboards/Sports/baseball-career.json`) plots one
  player's AVG, OBP, SLG and OPS, home runs, and ERA, WHIP and strikeouts per nine, by
  season. Its player variable lists everyone with 1,000 career plate appearances or 300
  career innings, named with their debut season. The board credits SABR and the Chadwick
  Baseball Bureau.

## Data sources and terms

- nflverse-data releases ship `.csv.gz` and `.parquet`. Play-by-play is about 22 MB of
  Parquet per season. A weekly player-stats file is about 1 MB gzipped per season.
- `nfl_data_py` was archived on 2025-09-25. Its successor, `nflreadpy`, is marked
  experimental, so pin its version.
- FTN charting is CC-BY-SA 4.0 and must carry the credit line "FTN Data via nflverse."
- Play-by-play carries no licence of its own, so the repositories' licence is the best
  reading. nflverse-data, which hosts the `pbp` release, is CC BY 4.0 by its `LICENSE.md`
  and its package `DESCRIPTION`. nflverse-pbp, which builds the data, is CC BY 4.0 by its
  `LICENSE.md`. The `pbp` release's notes set no terms. A release can carry other terms
  than its repository, as FTN charting does. CC BY requires credit to the licensor, so a
  board or notebook that shows play-by-play credits nflverse. Checked on 2026-12-17.
- MLB Advanced Media owns the Statcast and MLB Stats API data. Its terms allow individual,
  non-commercial, non-bulk use, and the exact text is unverified.
- **The Lahman database is CC BY-SA 3.0.** The 2025 release's README, dated 2025-12-10,
  licenses the work under Creative Commons Attribution-ShareAlike 3.0 in its copyright
  notice, and SABR holds the copyright. SABR's landing page,
  [the Lahman database page](https://sabr.org/lahman-database/), states no terms of its
  own. CC BY-SA
  requires credit to SABR, and a work built from the data carries the same licence. The
  Negro Leagues data in it is licensed to SABR from Seamheads.com. Checked on 2026-12-18.
- **SABR restructures Lahman in early 2027.** SABR's announcement of 2026-09-28 says the
  release covering the 2026 season standardises field names across the tables, uses
  `franchID` on the statistical tables, and folds postseason and All-Star stats into shared
  batting, pitching and fielding tables. On 2026-12-18 the current release was still the
  2025 one, which SABR released on 2026-01-02, in the old schema. Slice 7 loads that
  schema.
- Retrosheet requires its attribution notice.
- **The Chadwick register is ODC-By 1.0** by its repository's `README.md`, so a board that
  shows it credits the Chadwick Baseball Bureau. The repository is updated about weekly.

## Decisions

The operator ruled on 2026-12-17 to take every recommendation
([#11733](https://github.com/DanielH2018/server/issues/11733) has the ruling).

| # | Decision | Ruling | Needed by |
|---|---|---|---|
| D1 | Store for bulk data | Decided: a dedicated Postgres on a no-backup claim | Slice 2 |
| D2 | How code that needs more than the stdlib runs | Decided: a `sports` image built FROM the Airflow image, with dbt in its own venv, chosen per task by `executor_config`; this needs no new RBAC, while a KubernetesPodOperator would need a pod-create grant | Slice 3 |
| D3 | A BI tool beyond Grafana | Decided: none until slice 4 shows a gap; Metabase if one appears. Slice 4's section names the gaps it found | After slice 4 |
| D4 | How far back to backfill NFL play-by-play | Decided: 1999 onward | Slice 2 |
| D5 | How far back to backfill Statcast | Decided: the last three seasons, pulled slowly | Slice 8 |
| D6 | Where notebooks live | Decided: Git | Slice 5 |
| D7 | A separate repo for the analytics code | Decided: start in this repo | Slice 3 |

The operator takes one more look at D3 if slice 4 shows a gap.

D1 measured size: after the 1999-2025 backfill on 2026-12-17, `nfl.player_week` held 490,034 rows
across 28 seasons (1999-2026), and `pg_total_relation_size` was 109 MB (114,262,016 bytes). The
figure is a record, not an input, because D1 is decided.

## See also

- `docs/services/airflow-warehouse.md`, the warehouse and the catalogue of its DAGs.
- `k8s/roles/airflow/CLAUDE.md`, the rules every DAG follows.
