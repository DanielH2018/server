"""sports-db: who may reach the store, and the passwords its init script reads.

Run: uv run pytest tests/services/apps/test_sports_db.py
"""

from _k8s_render import rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES


def _defaults() -> dict:
    path = K8S_ROLES / "sports-db" / "defaults" / "main.yml"
    return as_object(yaml_fast.safe_load(path.read_text()), "sports-db defaults")


def _doc(kind: str, name: str) -> dict:
    return next(
        doc
        for _, _, doc in rendered_role_docs("sports-db")
        if doc.get("kind") == kind and doc["metadata"]["name"] == name
    )


def test_the_fence_admits_airflow_tasks_notebooks_and_grafana_on_5432_only():
    # fact: k8s/roles/sports-db/CLAUDE.md#Three callers, one fence
    [rule] = _doc("NetworkPolicy", "sports-db-callers")["spec"]["ingress"]
    own, grafana = rule["from"]

    callers = ["airflow-task", "jupyterlab"]
    # In the migrate phase the next instance dials this one to restore it.
    if _defaults()["sports_db_k8s_postgres_phase"] == "migrate":
        callers.append("sports-db-next")
    assert own["podSelector"]["matchExpressions"] == [
        {"key": "app", "operator": "In", "values": callers}
    ]
    assert grafana == {
        "namespaceSelector": {
            "matchLabels": {"kubernetes.io/metadata.name": "observability"}
        },
        "podSelector": {"matchLabels": {"app": "grafana"}},
    }
    assert rule["ports"] == [{"protocol": "TCP", "port": 5432}]
