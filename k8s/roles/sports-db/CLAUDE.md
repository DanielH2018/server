# sports-db — the Postgres that holds the sports analytics data

See repo-root `CLAUDE.md` for shared conventions, and `docs/services/sports-analytics.md` for
the milestone's plan and the decisions behind this store.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=sports-db` gates the rollout
- **Image:** `postgres` (`k8s_postgres_image`)
- **Route:** none (its builder writes no `ingressroute.yaml`)
- **Claim:** `sports-db-data-19` (no backup (listed in k3s_longhorn_nobackup_volumes))
<!-- /generated_from -->

## One `sports` database, a writer and a read-only role

- **Every sports table shares the `sports` database.** dbt cannot join across Postgres
  databases, so the NFL tables and the marts built on them live side by side here.
- **`k8s/roles/sports-db/files/postgres-init/10-sports.sh` creates two login roles.**
  `sports_writer` owns the database, and Airflow's task pods load with it. `sports_reader`
  gets SELECT on every table the writer creates, through default privileges, and Grafana's
  "Sports" datasource and the jupyterlab notebooks read with it. It reads the raw schemas as
  well as the marts. The default privileges grant no schema access, so a
  loader that creates a schema must grant `sports_reader` USAGE on it.
  `k8s/roles/airflow/files/dags/homelab_warehouse/warehouse.py:ensure_schema` grants it to the
  connected database's `<database>_reader`, so the reader's name must stay `sports_reader`.
- **The init script runs only on an empty data directory.** To rotate
  `sports_db_writer_password` or `sports_db_reader_password`, the operator runs
  `ALTER ROLE … PASSWORD` in the pod after the new value deploys. The superuser is the
  image's `postgres`, whose password is `sports_db_postgres_password`.
- **The passwords are hex.** A task pod reads the writer's inside a `postgresql://` URL,
  where `/` and `+` break the parse.

## The claim is never backed up

- **`sports-db-data-19` is under `no_backup_claims`.** Every row re-derives from a public
  source, nflverse. A lost volume costs a backfill, not data. Each NFL DAG reloads a whole
  season in one transaction, and each NFL DAG's scheduled run backfills every season it
  lacks (`k8s/roles/airflow/files/dags/homelab_warehouse/nfl_stats.py:seasons_to_load`), so
  one run refills an empty store.
- **The claim is 20Gi** (`k8s/roles/sports-db/defaults/main.yml:sports_db_k8s_size`).
  Play-by-play from 1999 holds about 1.3 million rows of about 370 columns, roughly 4 GiB in
  Postgres. A Longhorn volume expands in place.

## Three callers, one fence

- **`sports-db-callers` admits `airflow-task`, `jupyterlab` and observability's Grafana to
  5432** (`scripts/renderer/builders/postgres.py:callers_networkpolicy`). The caller census on
  2026-12-17 found no other: the store has no route, and only the sports DAGs and the
  "Sports" datasource connected to it. The jupyterlab role's notebooks read it as
  `sports_reader`, the role Grafana reads with
  (`tests/services/apps/test_sports_db.py::test_the_fence_admits_airflow_tasks_notebooks_and_grafana_on_5432_only`).
  The dbt task of `sports_dbt` runs on the `sports` image
  but carries the same `app: airflow-task` label, so the fence admits it unchanged. A new
  caller is an `app` in the role's `builder.py`.
- **The Postgres shape is shared with airflow's warehouse.**
  `scripts/renderer/builders/postgres.py:manifests` writes the init-script ConfigMap, the
  Service and the `Recreate` Deployment for both, so a fix to one reaches the other.

## A move to the next Postgres major is a phase default, `sports_db_k8s_postgres_phase`

- **`off` serves one instance, `migrate` restores it into a second instance, and `cutover` serves from the next major.**
  While the phase is `off`, the role declares no next image and no next claim. To start a move,
  set the phase to `migrate` and add `sports_db_k8s_postgres_next_image` and
  `sports_db_k8s_postgres_next_claim`, the next major's pin and a new claim name.
  `scripts/renderer/builders/postgres.py:upgrade` reads them only outside `off`.
  `scripts/renderer/builders/postgres.py:manifests` renders `sports-db-next` on the next claim in
  `migrate`. Its one init script, `scripts/renderer/job_files/pg_restore_from_old.sh`,
  pipes `pg_dumpall` from `sports-db` into the local server, then compares roles, databases,
  extensions and an exact `count(*)` per table. It leaves `$PGDATA/RESTORE_INCOMPLETE` until
  every step passes, and the next pod stays unready while that file exists
  (`tests/services/apps/test_postgres_upgrade.py::test_a_next_major_instance_is_unready_while_the_restore_marker_exists`).
- **`cutover` keeps the old claim as the rollback point.** `sports-db` serves from the next
  image and claim, and the old claim stays declared and unmounted. A later PR ends the move, for
  this role and airflow together, because both run `k8s_postgres_image`:
  it moves the next image into `k8s_postgres_image`, the next claim into `sports_db_k8s_claim`,
  sets the phase back to `off`, removes the old claim from `k8s/services.yml` and the next keys
  from the defaults, and carries a `Removes-Object:` line in a commit message for the old PVC.
  The renderer labels every claim `kustomize.toolkit.fluxcd.io/prune: disabled`, so the merge
  leaves the old PVC and its volume in place. Once that PR settles, the operator deletes the
  claim with `sudo k3s kubectl -n homelab delete pvc <old claim>`, and the StorageClass's
  `Delete` policy removes the volume. Do it before the next 03:30 UTC `daily-backup`: a claim
  that left its tier list joins the `default` group, which that job backs up even detached.
- **A change that leaves `off` also lists the next claim under `no_backup_claims` in `k8s/services.yml`.** A `longhorn` claim in no tier list backs up daily to B2.
