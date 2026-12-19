"""The Postgres major-upgrade phases of sports-db and airflow, rendered at each phase.

Both roles build their Postgres through `scripts/renderer/builders/postgres.py`, so one table
of their names drives every test. Each test sets the role's phase default over the render.

Run: uv run pytest tests/services/apps/test_postgres_upgrade.py
"""

import os
from dataclasses import dataclass
from typing import Any

import pytest

from _k8s_render import pod_spec, render_texts
from lib import yaml_fast
from lib.proc_testing import fake_bin, run
from renderer.builders import postgres


@dataclass(frozen=True)
class Role:
    name: str
    instance: str
    phase: str
    claim: str
    claim_19: str
    init_file: str
    callers: tuple[str, ...]


ROLES = [
    Role(
        "sports-db",
        "sports-db",
        "sports_db_k8s_postgres_phase",
        "sports-db-data",
        "sports-db-data-19",
        "10-sports.sh",
        ("airflow-task", "jupyterlab"),
    ),
    Role(
        "airflow",
        "airflow-postgres",
        "airflow_k8s_postgres_phase",
        "airflow-postgres-data",
        "airflow-postgres-data-19",
        "10-warehouse.sh",
        (
            "airflow",
            "airflow-scheduler",
            "airflow-dag-processor",
            "airflow-task",
            "airflow-db-clean",
        ),
    ),
]
OLD_IMAGE_PREFIX = "postgres:17."
NEW_IMAGE_PREFIX = "postgres:19."


def _docs(role: Role, phase: str) -> dict[tuple[str, str], Any]:
    """Every document the role renders at `phase`, by (kind, name)."""
    texts = render_texts({role.phase: phase}, only=frozenset({role.name}))
    docs: dict[tuple[str, str], Any] = {}
    for _, _, text in texts:
        parsed: list[Any] = list(yaml_fast.safe_load_all(text))
        for doc in parsed:
            if isinstance(doc, dict) and doc.get("kind"):
                docs[doc["kind"], doc["metadata"]["name"]] = doc
    return docs


def _container(doc: dict) -> dict:
    [container] = pod_spec(doc)["containers"]
    return container


def _claim_of(doc: dict) -> str:
    [volume] = [v for v in pod_spec(doc)["volumes"] if "persistentVolumeClaim" in v]
    return volume["persistentVolumeClaim"]["claimName"]


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_off_phase_renders_the_old_instance_alone(role):
    docs = _docs(role, "off")
    deployment = docs[("Deployment", role.instance)]

    assert _container(deployment)["image"].startswith(OLD_IMAGE_PREFIX)
    assert _claim_of(deployment) == role.claim
    assert not [key for key in docs if key[1].endswith("-19")]
    assert docs[("ConfigMap", f"{role.instance}-init")]["data"].keys() == {
        role.init_file
    }


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_migrate_phase_adds_a_19_instance_that_restores_the_old_one(role):
    docs = _docs(role, "migrate")
    old = docs[("Deployment", role.instance)]
    new = docs[("Deployment", f"{role.instance}-19")]
    script = docs[("ConfigMap", f"{role.instance}-19-init")]["data"]

    assert _container(old)["image"].startswith(OLD_IMAGE_PREFIX)
    assert _claim_of(old) == role.claim
    assert _container(new)["image"].startswith(NEW_IMAGE_PREFIX)
    assert _claim_of(new) == role.claim_19
    assert docs[("Service", f"{role.instance}-19")]["spec"]["selector"] == {
        "app": f"{role.instance}-19"
    }
    assert script.keys() == {postgres.RESTORE_INIT}
    env = {e["name"]: e.get("value") for e in _container(new)["env"]}
    assert env["PG_RESTORE_SOURCE_HOST"] == role.instance
    assert env["PG_RESTORE_MARKER"] == postgres.RESTORE_MARKER


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_19_instance_authenticates_with_the_old_instances_password(role):
    docs = _docs(role, "migrate")

    def password(name: str) -> dict:
        env = {e["name"]: e for e in _container(docs[("Deployment", name)])["env"]}
        return env["POSTGRES_PASSWORD"]["valueFrom"]["secretKeyRef"]

    assert password(f"{role.instance}-19") == password(role.instance)


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_migrate_phase_declares_the_19_claim_beside_the_old_one(role):
    claims = {
        key[1]: doc
        for key, doc in _docs(role, "migrate").items()
        if key[0] == "PersistentVolumeClaim"
    }

    assert claims.keys() == {role.claim, role.claim_19}
    assert claims[role.claim_19]["spec"] == claims[role.claim]["spec"]


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_migrate_fence_admits_the_19_instance_to_the_old_one(role):
    fence = _docs(role, "migrate")[("NetworkPolicy", f"{role.instance}-callers")]
    [rule] = fence["spec"]["ingress"]
    [expression] = rule["from"][0]["podSelector"]["matchExpressions"]

    assert expression["values"] == [*role.callers, f"{role.instance}-19"]
    assert fence["spec"]["podSelector"] == {"matchLabels": {"app": role.instance}}


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_cutover_phase_serves_the_role_from_the_19_image_and_claim(role):
    docs = _docs(role, "cutover")
    deployment = docs[("Deployment", role.instance)]

    assert _container(deployment)["image"].startswith(NEW_IMAGE_PREFIX)
    assert _claim_of(deployment) == role.claim_19
    assert not [
        key
        for key in docs
        if key[1].endswith("-19") and key[0] != "PersistentVolumeClaim"
    ]
    assert {key[1] for key in docs if key[0] == "PersistentVolumeClaim"} == {
        role.claim,
        role.claim_19,
    }
    assert docs[("ConfigMap", f"{role.instance}-init")]["data"].keys() == {
        role.init_file
    }


def _readiness(doc: dict) -> list[str]:
    return _container(doc)["readinessProbe"]["exec"]["command"]


@pytest.mark.parametrize(
    ("phase", "instance"), [("migrate", "{}-19"), ("cutover", "{}")]
)
@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_a_19_instance_is_unready_while_the_restore_marker_exists(
    role, phase, instance, tmp_path
):
    command = _readiness(
        _docs(role, phase)[("Deployment", instance.format(role.instance))]
    )
    stubs = fake_bin(tmp_path / "bin", pg_isready="exit 0\n")
    env = {**os.environ, "PGDATA": str(tmp_path)}

    def ready() -> bool:
        return run(command, env=env, stub_bin=stubs).returncode == 0

    marker = tmp_path / postgres.RESTORE_MARKER
    marker.touch()
    assert not ready()
    marker.unlink()
    assert ready()


@pytest.mark.parametrize("role", ROLES, ids=lambda role: role.name)
def test_the_old_instances_readiness_probe_ignores_the_marker(role):
    command = _readiness(_docs(role, "migrate")[("Deployment", role.instance)])

    assert command[0] == "pg_isready"


def test_an_unknown_phase_is_refused():
    with pytest.raises(ValueError, match="migarte"):
        postgres.Upgrade("migarte", "postgres:19", "claim-19")


AIRFLOW = ROLES[1]
AIRFLOW_WRITERS = ("airflow", "airflow-scheduler", "airflow-dag-processor")


def test_airflow_runs_no_writer_while_its_postgres_migrates():
    docs = _docs(AIRFLOW, "migrate")

    assert {
        name: docs[("Deployment", name)]["spec"]["replicas"] for name in AIRFLOW_WRITERS
    } == dict.fromkeys(AIRFLOW_WRITERS, 0)
    assert docs[("CronJob", "airflow-db-clean")]["spec"]["suspend"] is True


@pytest.mark.parametrize("phase", ["off", "cutover"])
def test_airflow_runs_its_writers_outside_the_migrate_phase(phase):
    docs = _docs(AIRFLOW, phase)

    assert {
        name: docs[("Deployment", name)]["spec"]["replicas"] for name in AIRFLOW_WRITERS
    } == dict.fromkeys(AIRFLOW_WRITERS, 1)
    assert "suspend" not in docs[("CronJob", "airflow-db-clean")]["spec"]
