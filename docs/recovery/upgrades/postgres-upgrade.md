# Upgrading Postgres

Airflow (`airflow-postgres`) and sports-db each run their own Postgres. Both run the image
`k8s_postgres_image` in `k8s/vars.yml`. A move to the next major is a phase default in the role,
`airflow_k8s_postgres_phase` or `sports_db_k8s_postgres_phase`, and it is `off` unless a move is
under way.

| Phase | What serves |
|---|---|
| `off` | One instance. The role declares no next image and no next claim. |
| `migrate` | The same instance, while a second instance, `<name>-next`, restores from it. |
| `cutover` | The service's own name, on the next image and claim. |

## Where the two services differ

| | airflow | sports-db |
|---|---|---|
| Variable prefix, `<prefix>` below | `airflow_k8s` | `sports_db_k8s` |
| Claim variable | `airflow_k8s_postgres_claim` | `sports_db_k8s_claim` |
| Backup list of the next claim, in `k8s/services.yml` | `r2_backup_claims` | `no_backup_claims` |
| Outage in `migrate` | The scheduler scales to 0, so the PR declares it | None |
| Also repointed when the move ends | `k8s_autodeploy_snapshot_pvcs` and `flux_snapshot_migrators` | Nothing |

## Steps

1. In the role's `defaults/main.yml`, set the phase to `migrate`. Add `<prefix>_postgres_next_image`
   (the next major's pin) and `<prefix>_postgres_next_claim` (a new claim name).
2. In the same change, list the next claim in its backup list. A `longhorn` claim in no tier list
   backs up daily to B2.
3. For airflow, put this line in a commit message and push it before the first `land.sh`:

    ```text
    Intended-Outage: airflow http://airflow-scheduler.homelab.svc.cluster.local:8974/health
    ```

    With the line the landing ends `VERDICT: intended-outage`, and without it `unhealthy`. Any other
    failing input still ends it `unhealthy`. See
    [A PR that stops a workload on purpose](../../deploy/landing/landing.md#a-pr-that-stops-a-workload-on-purpose).

4. Land the PR. Then check that the successor's pod is Ready, for both services before `cutover`:

    ```bash
    kubectl -n homelab get pods -l app=airflow-postgres-next
    kubectl -n homelab get pods -l app=sports-db-next
    ```

5. Set the phase to `cutover` and land it. The service serves from the next image and claim. The old
   claim stays declared and unmounted, as the rollback point.
6. End the move for both services in one later PR:

    - Move the next image into `k8s_postgres_image`, and each next claim into its claim variable.
    - Set each phase back to `off`, and remove the `next` keys from the defaults.
    - Remove each old claim from `k8s/services.yml`.
    - For airflow, repoint `k8s_autodeploy_snapshot_pvcs` and `flux_snapshot_migrators`.
    - Add a `Removes-Object:` line for each old claim to a commit message, as
      [Removing an object on purpose](../../deploy/flux-deploy-plane.md#removing-an-object-on-purpose)
      describes.

7. The merge leaves each old claim and its volume in place. Once that PR settles, delete each old
   claim, and do it before the next 03:30 UTC `daily-backup`:

    ```bash
    sudo k3s kubectl -n homelab delete pvc <old claim>
    ```

    The StorageClass's `Delete` policy removes the volume. A claim that left its tier list joins the
    `default` group, which that job backs up even while the volume is detached.

## Why it works this way

The successor's one init script, `scripts/renderer/job_files/pg_restore_from_old.sh`, pipes
`pg_dumpall` from the serving instance into its own server. It then compares roles, databases,
extensions and an exact row count per table. It leaves `$PGDATA/RESTORE_INCOMPLETE` until every step
passes, and the successor's pod stays unready while that file exists
(`tests/services/apps/test_postgres_upgrade.py::test_a_next_major_instance_is_unready_while_the_restore_marker_exists`).
The renderer labels every claim `kustomize.toolkit.fluxcd.io/prune: disabled`, so Flux never prunes
the old claim.
