"""Each Grafana Postgres datasource reaches a login its store creates.

observability renders one `grafana-<name>-datasource` Secret per Postgres Grafana reads. The
provisioning file inside names a host, a database and a user, and each must match what
another role renders: the store's Service, and the `CREATE ROLE` and `CREATE DATABASE` lines
of its init script. A mismatch renders and deploys green, and the datasource fails only when
a panel queries it.
"""

import re

from lib import yaml_fast
from lib.json_types import JsonObject, as_object, as_object_list
from _k8s_render import rendered_role_docs

# Each datasource, mapped to the role that renders its store.
STORE_ROLES = {"sports": "sports-db", "warehouse": "airflow"}
PORT = 5432


def datasource_problems(datasource: dict, docs: list[dict]) -> list[str]:
    """Why `datasource` does not reach a Service and a login that `docs` render."""
    host, _, port = str(datasource.get("url", "")).partition(":")
    service, _, rest = host.partition(".")
    namespace = rest.removesuffix(".svc.cluster.local")
    services = {
        (doc["metadata"]["name"], doc["metadata"].get("namespace"))
        for doc in docs
        if doc.get("kind") == "Service"
    }
    problems = []
    if (service, namespace) not in services or port != str(PORT):
        problems.append(
            f"url {datasource.get('url')} names no rendered Service on {PORT}"
        )
    init = "\n".join(
        str(script)
        for doc in docs
        if doc.get("kind") == "ConfigMap"
        and doc["metadata"]["name"] == f"{service}-init"
        for script in (doc.get("data") or {}).values()
    )
    user = datasource.get("user")
    database = (datasource.get("jsonData") or {}).get("database")
    if not re.search(rf"CREATE ROLE {user} LOGIN\b", init):
        problems.append(f"user {user} is created by no init script of {service}")
    if not re.search(rf"CREATE DATABASE {database}\b", init):
        problems.append(
            f"database {database} is created by no init script of {service}"
        )
    return problems


def _datasources() -> dict[str, JsonObject]:
    """Each rendered Postgres datasource's provisioning entry, keyed by its Secret's key stem."""
    found = {}
    for _role, _name, doc in rendered_role_docs("observability"):
        name = doc["metadata"]["name"]
        if doc.get("kind") != "Secret" or not re.fullmatch(
            r"grafana-.+-datasource", name
        ):
            continue
        for key, text in (doc.get("stringData") or {}).items():
            provisioning = as_object(yaml_fast.safe_load(text), key)
            for entry in as_object_list(provisioning["datasources"], key):
                if entry.get("type") == "grafana-postgresql-datasource":
                    found[key.removesuffix(".yaml")] = entry
    return found


def _store_docs(name: str) -> list[dict]:
    return [doc for _role, _tpl, doc in rendered_role_docs(STORE_ROLES[name])]


def test_every_postgres_datasource_reaches_a_login_its_store_creates():
    datasources = _datasources()
    assert set(datasources) == set(STORE_ROLES)
    problems = {
        name: datasource_problems(entry, _store_docs(name))
        for name, entry in datasources.items()
    }
    assert problems == {name: [] for name in STORE_ROLES}


def test_a_datasource_logging_in_as_a_role_the_store_never_creates_is_flagged():
    entry = {**_datasources()["sports"], "user": "warehouse_reader"}
    problems = datasource_problems(entry, _store_docs("sports"))
    assert problems == [
        "user warehouse_reader is created by no init script of sports-db"
    ]
