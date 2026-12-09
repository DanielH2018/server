"""The `airflow-db-clean` CronJob prunes the metadata database with the scheduler's credential.

Run: uv run pytest tests/services/apps/test_airflow_db_clean.py
"""

from _k8s_render import rendered_docs


def _airflow_doc(kind: str, name: str) -> dict:
    return next(
        doc
        for role, _, doc in rendered_docs()
        if role == "airflow"
        and doc.get("kind") == kind
        and doc["metadata"]["name"] == name
    )


def _clean_pod() -> dict:
    cronjob = _airflow_doc("CronJob", "airflow-db-clean")
    return cronjob["spec"]["jobTemplate"]["spec"]["template"]


def test_the_cronjob_deletes_rows_past_the_cutoff_without_archiving_them():
    (container,) = _clean_pod()["spec"]["containers"]
    script = container["args"][-1]

    assert script.startswith("exec airflow db clean ")
    assert "--clean-before-timestamp \"$(date -u -d '90 days ago' " in script
    assert "--skip-archive" in script
    assert "--yes" in script


def test_the_cronjob_runs_the_schedulers_image_with_its_metadata_connection():
    scheduler = _airflow_doc("Deployment", "airflow-scheduler")
    (scheduler_container,) = scheduler["spec"]["template"]["spec"]["containers"]
    (container,) = _clean_pod()["spec"]["containers"]
    env = {item["name"] for item in container["env"]}

    assert container["image"] == scheduler_container["image"]
    assert "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN" in env


def test_the_postgres_fence_admits_the_cronjobs_pod():
    fence = _airflow_doc("NetworkPolicy", "airflow-postgres-callers")
    [same_namespace] = fence["spec"]["ingress"][0]["from"][0]["podSelector"][
        "matchExpressions"
    ]

    assert _clean_pod()["metadata"]["labels"]["app"] in same_namespace["values"]
