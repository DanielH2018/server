# Sports Analytics

The sports setup loads public NFL data into its own Postgres, builds summary tables with dbt, and
shows them on a Grafana board and in Jupyter notebooks. A small model predicts each game's winner.
It exists so the operator can learn data engineering and ML. It holds no live in-game data.

## Where the data comes from

All of it comes from [nflverse-data](https://github.com/nflverse/nflverse-data) release assets,
as `.csv.gz` files. The loads read each file by its direct URL with no token, so they spend no
GitHub API quota. Airflow runs the loads, preferring daniel-server.

| DAG | Runs | Loads |
|---|---|---|
| `nfl_pbp` | 11:15 UTC daily | `nfl.game` (schedules), `nfl.roster`, `nfl.player_week` (each player's weekly passing, rushing, receiving and fantasy points) and `nfl.play` (play-by-play) |
| `sports_dbt` | after `nfl_pbp` | the dbt models |
| `nfl_win_probability` | after `nfl_pbp` | `nfl_model.predictions` |

- **One load replaces one season in one transaction.** nflverse rebuilds whole seasons when it
  corrects a stat. A failed download leaves the season as it was.
- **`nfl.game` is replaced whole on each run**, from the one file that holds every season, so next
  season's games are there as soon as nflverse publishes them, about May. A file that lacks a
  season from 1999 to the current one fails the run and leaves the table as it was.
- **A scheduled run reloads the current season, then every season from 1999 that the store
  lacks.** One run therefore fills an empty store. A new season starts on the Monday after the
  September kickoff. The offseason reloads the season just finished. A past season that is loaded is
  not read again. If nflverse corrects one, reload it by hand, as the next point says.
- **To reload chosen seasons**, trigger the DAG in the Airflow UI with the `seasons` param set to
  a list, such as `[1999, 2000, 2001]`. A repeat is safe.
- **Each table keeps a typed subset of its file.** A play-by-play row has 372 columns. To add
  one, add it to the table in
  `k8s/roles/airflow/files/dags/homelab_warehouse/nfl_plays.py`, run `ALTER TABLE` in the store,
  and reload every season.
- **The `nfl_pbp` tasks have a 1Gi memory limit**, because one season of plays does not fit in
  the task pod's default.

## The store

The `sports-db` role (`k8s/roles/sports-db/`) runs Postgres, preferring daniel-server. Every
table is in one `sports` database, because dbt cannot join across Postgres databases.

- `sports_writer` owns the database, and the DAGs load with it.
- `sports_reader` is read-only. Grafana's "Sports" datasource and the notebooks use it.
- A NetworkPolicy admits only Airflow's task pods, JupyterLab and Grafana.

**The claim is never backed up.** Every row can be downloaded again, so a lost volume costs a
backfill. The operator ruled on 2026-12-18 that football data goes to neither R2 nor B2.

## How you know a load worked

Each DAG's `check` task reads its tables back from the store. It records the pass in the
warehouse's `meta.check_log`, not in the store, so the record survives a lost store. The
[Airflow warehouse](airflow-warehouse.md) freshness check reads that log and names a DAG with no
passed record. A store outage fails every sports DAG's check.

`nfl_pbp` records a pass only when every season the run loaded passes. A
failed check removes the pass the DAG recorded earlier the same day.

## The dbt project

The project is `k8s/roles/airflow/files/dbt/`. `sports_dbt` runs `dbt build` over it, so a failed
dbt test fails the task.

- **Staging views** in `nfl_staging` name each play's offence and defence, turn 0/1 flags into
  booleans, and read blank counts as zeros.
- **Mart tables** in `nfl_mart`: `team_week_epa` (each team's offensive and defensive EPA per
  week), `qb_week` (each passer's pass plays, QB EPA and mean CPOE) and `player_week_usage` (each
  player's share of the team's targets and carries). The target share is empty for 2003 to 2008,
  because the source holds almost no targets for those seasons. EPA is expected points added. CPOE is
  completion percentage over expected. A play that a penalty cancels has no named passer, so
  `qb_week` leaves it out.
- **Tests** check keys for uniqueness and nulls, the season type, and that each share is between
  0 and 1.
- **Read access** comes from the project's `on-run-end` hook, which grants `sports_reader` USAGE
  on each schema the run built.

The task runs on the Airflow image, like every task. The image holds dbt in its own venv at
`/opt/dbt`, so dbt's pins never move Airflow's (`k8s/roles/airflow/templates/Dockerfile.j2`).

## The board

Grafana's "NFL season" board
(`k8s/roles/observability/files/dashboards/Sports/nfl-season.json`) shows one season. The
`season` variable picks it, and the `player` variable picks a player.

- **Marts last built** shows the hours since `sports_dbt` last passed its check. It turns red at
  27 hours, and reads "never built" when there is no pass.
- **Past games with no score** counts games of the newest loaded season that were played more
  than 2 days ago and have no score. It turns red at 1, which catches an nflverse schedule that
  stopped updating while the nightly load still passes. It reads "no games loaded" when the
  season has no rows.
- **Games** lists the season's games up to the week being played, newest week first: kickoff in
  Central time, the model's home win probability, the spread, and the score once played. It starts
  from `nfl.game`, so a game with no point spread still shows.
- **Brier score, season** shows the model. A Brier score is the mean squared gap between
  prediction and result. Lower is better, and a coin flip scores 0.25.
- **Teams** lists each team's regular-season EPA per play on attack and in defence, the two added,
  and the same sum over the team's last four games.
- **QB leaderboard** ranks passers by QB EPA per pass play. A passer needs 10 pass plays per week
  the season has played. Click a name to see that player's weekly trend.
- **Weekly target and carry share**, **Weekly passing efficiency** and **Weekly PPR points** follow
  the chosen player. The player list holds only players with PPR points in the season.

Grafana is the only BI tool. Metabase is the candidate if the board hits a gap that matters.

## Notebooks

The `jupyterlab` role runs JupyterLab, preferring daniel-server, at `jupyter.local.<domain>`. It
has no public route. Authelia asks for two factors, then Jupyter asks for its own token.
`k8s/roles/jupyterlab/CLAUDE.md` says how to read the token.

- **A notebook worth keeping lives in Git** under `k8s/roles/jupyterlab/files/notebooks/`. The
  pod shows it read-only at `/home/notebook/git`.
- **Scratch work goes in `/home/notebook/work`**, which is backed up weekly to B2. To keep a
  scratch notebook, download it and commit it under `files/notebooks/`.
- **`psycopg.connect()` needs no arguments.** It connects to the store as `sports_reader`.
- **The notebook image installs `polars` and `nflreadpy`** from
  `k8s/roles/jupyterlab/templates/Dockerfile.j2`. No DAG imports either.

`team_epa.ipynb` plots each team's offensive against defensive EPA. `win_probability.ipynb` fits
the model below, scores each season, and plots its calibration.

## The model

The model predicts the home team's chance of winning, before kickoff. It is a logistic regression
on the home spread and the difference in the two teams' rest. It is a pre-game model, because the
board shows games not yet played.

- **Each season is predicted only from the seasons before it**, once three earlier seasons hold a
  decided game. So each stored prediction is one the model could have made before the game.
- **nflverse's win probability is the yardstick.** Each row carries nflverse's `wp` and
  `vegas_wp` from the game's first play. `vegas_wp` uses the spread, and `wp` does not.
- **The DAG refits every night** and replaces `nfl_model.predictions` whole. No stored
  coefficient can go stale. The code is
  `k8s/roles/airflow/files/dags/homelab_warehouse/win_probability.py`, and the notebook imports
  the same file.
- **The check fails** on an empty table, a probability outside 0-1, or a season that scores worse
  than a coin flip over 100 or more games. It passes in the offseason.

## Licences and credit

- **Play-by-play and schedules are CC BY 4.0.** A board or notebook that shows them credits
  nflverse. The `pbp` release's notes set no terms, so this rests on the `LICENSE.md` of
  `nflverse-data` and `nflverse-pbp`, checked on 2026-12-17.
- **A release can carry other terms than its repository.** FTN charting is CC-BY-SA 4.0 and must
  carry the line "FTN Data via nflverse."
- **Pin `nflreadpy`.** It is marked experimental.

## Why it works this way

- **2026-12-17.** The store is a separate Postgres with no backup, the backfill starts at 1999,
  notebooks live in Git, and the code stays in this repo
  ([ruling](https://github.com/DanielH2018/server/issues/11733)).
- **2026-12-17.** A `sports` image with `executor_config` needs no new RBAC. A
  KubernetesPodOperator would need permission to create pods.
- **2026-12-18.** The operator dropped MLB from the scope, so the setup is NFL only.
- **2026-12-28.** The operator reversed the separate `sports` image of 2026-12-17. One Airflow
  image holds dbt in a venv of its own, which keeps dbt's versions apart from Airflow's. No DAG
  came to use `polars`, and a second image was a second build to keep current.

## See also

- [Airflow warehouse](airflow-warehouse.md), the warehouse and its DAGs.
- `k8s/roles/airflow/CLAUDE.md`, the rules every DAG follows.
