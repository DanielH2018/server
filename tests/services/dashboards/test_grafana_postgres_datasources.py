"""Each Grafana Postgres datasource reaches a login its store creates.

observability renders one `grafana-<name>-datasource` Secret per Postgres Grafana reads. The
provisioning file inside names a host, a database, a user and a password, and each must match
what another role renders: the store's Service, the `CREATE ROLE` and `CREATE DATABASE` lines
of its init script, and the Secret value its Deployment injects for that role's password. A
mismatch renders and deploys green, and the datasource fails only when a panel queries it.

Airflow's task pods log in to the same two stores as their writers, through the
`AIRFLOW_CONN_<NAME>` URLs of the pod template, and are held to the same check.
"""

import re
from urllib.parse import urlsplit

import pytest

from lib import yaml_fast
from lib.json_types import JsonObject, as_object, as_object_list
from _k8s_render import pod_spec, rendered_role_docs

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
    role = re.search(rf"CREATE ROLE {user} LOGIN PASSWORD :'(\w+)'", init)
    if not role:
        problems.append(f"user {user} is created by no init script of {service}")
    else:
        env = re.search(rf'-v {role.group(1)}="\$(\w+)"', init)
        password = (datasource.get("secureJsonData") or {}).get("password")
        if not env or password != _injected(docs, service, env.group(1)):
            problems.append(
                f"the password of {user} is not the one {service}'s init script sets"
            )
    if not re.search(rf"CREATE DATABASE {database}\b", init):
        problems.append(
            f"database {database} is created by no init script of {service}"
        )
    return problems


def _injected(docs: list[dict], workload: str, env: str) -> str | None:
    """The Secret value `workload`'s Deployment injects as the env var `env`."""
    refs = [
        entry["valueFrom"]["secretKeyRef"]
        for doc in docs
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == workload
        for container in pod_spec(doc).get("containers") or []
        for entry in container.get("env") or []
        if entry.get("name") == env and "secretKeyRef" in (entry.get("valueFrom") or {})
    ]
    return next(
        (
            (doc.get("stringData") or {}).get(ref["key"])
            for ref in refs
            for doc in docs
            if doc.get("kind") == "Secret" and doc["metadata"]["name"] == ref["name"]
        ),
        None,
    )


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


def test_a_datasource_carrying_the_writers_password_is_flagged():
    docs = _store_docs("sports")
    writer = _injected(docs, "sports-db", "SPORTS_WRITER_PASSWORD")
    assert writer
    entry = {**_datasources()["sports"], "secureJsonData": {"password": writer}}
    assert datasource_problems(entry, docs) == [
        "the password of sports_reader is not the one sports-db's init script sets"
    ]


def _task_pod_connection(name: str) -> dict:
    """Airflow's task pod connection `name`, shaped as a datasource entry with its password."""
    docs = [doc for _role, _tpl, doc in rendered_role_docs("airflow")]
    template = next(
        doc
        for doc in docs
        if doc.get("kind") == "ConfigMap"
        and doc["metadata"]["name"] == "airflow-pod-template"
    )
    pod = as_object(
        yaml_fast.safe_load(template["data"]["pod-template.yaml"]), "pod-template.yaml"
    )
    spec = as_object(pod["spec"], "spec")
    (base,) = as_object_list(spec["containers"], "containers")
    env = {str(entry["name"]): entry for entry in as_object_list(base["env"], "env")}
    url = urlsplit(str(env[f"AIRFLOW_CONN_{name.upper()}"]["value"]))
    variable = re.fullmatch(r"\$\((\w+)\)", url.password or "")
    assert variable, f"AIRFLOW_CONN_{name.upper()} carries no $(VAR) password"
    source = as_object(env[variable.group(1)]["valueFrom"], "valueFrom")
    ref = as_object(source["secretKeyRef"], "secretKeyRef")
    secret = next(
        doc.get("stringData") or {}
        for doc in docs
        if doc.get("kind") == "Secret" and doc["metadata"]["name"] == ref["name"]
    )
    return {
        "url": url.netloc.rpartition("@")[2],
        "user": url.username,
        "jsonData": {"database": url.path.lstrip("/")},
        "secureJsonData": {"password": secret.get(ref["key"])},
    }


@pytest.mark.parametrize("name", sorted(STORE_ROLES))
def test_each_task_pod_connection_reaches_a_login_its_store_creates(name):
    connection = _task_pod_connection(name)

    assert connection["user"] == f"{name}_writer"
    assert datasource_problems(connection, _store_docs(name)) == []
