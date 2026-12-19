"""sports-db's manifests: the Postgres that holds the `sports` database, and its fence."""

from renderer.builders import postgres, workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest

NAME = "sports-db"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    resources = workload.container_resources(
        cpu_limit=ctx["sports_db_k8s_cpu_limit"],
        mem_limit=ctx["sports_db_k8s_mem_limit"],
        cpu_request=ctx["sports_db_k8s_cpu_request"],
        mem_request=ctx["sports_db_k8s_mem_request"],
    )
    init = role_file(ctx, "files/postgres-init/10-sports.sh")
    upgrade = postgres.Upgrade(
        ctx["sports_db_k8s_postgres_phase"],
        ctx["sports_db_k8s_postgres19_image"],
        ctx["sports_db_k8s_claim_19"],
    )
    return {
        "networkpolicy.yaml": [
            # airflow's task pods load the store; Grafana's "Sports" datasource and the
            # jupyterlab notebooks read it.
            postgres.callers_networkpolicy(
                ctx, NAME, ["airflow-task", "jupyterlab"], upgrade
            )
        ],
        "postgres.yaml": postgres.manifests(
            ctx,
            NAME,
            image=ctx["sports_db_k8s_image"],
            uid=ctx["sports_db_k8s_uid"],
            superuser="postgres",
            secret=NAME,
            secret_env={
                "POSTGRES_PASSWORD": "POSTGRES_PASSWORD",
                "SPORTS_WRITER_PASSWORD": "SPORTS_WRITER_PASSWORD",
                "SPORTS_READER_PASSWORD": "SPORTS_READER_PASSWORD",
            },
            claim=ctx["sports_db_k8s_claim"],
            init_scripts={"10-sports.sh": init},
            resources=resources,
            node=ctx["sports_db_k8s_node"],
            upgrade=upgrade,
        ),
    }
