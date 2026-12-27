"""Airflow's task pods run the scheduler's image, or the sports image a task selects, at GHCR.

The pod template is ConfigMap text, so the role writes the ref into it
(`k8s/roles/airflow/builder.py:pod_template_configmap`). A task that needs dbt selects the
sports image through its `executor_config`, which reads the ref from `SPORTS_IMAGE`.
"""

import re

from _k8s_render import rendered_build_text, rendered_role_docs
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.images import GHCR

DBT_PROJECT = K8S_ROLES / "airflow" / "files" / "dbt"


def _container(name: str) -> dict:
    """The one container of an airflow Deployment, or of the task-pod template."""
    docs = {
        (doc["kind"], doc["metadata"]["name"]): doc
        for _role, _tpl, doc in rendered_role_docs("airflow")
    }
    if name == "task-pod":
        template = docs["ConfigMap", "airflow-pod-template"]["data"]
        pod: dict = as_object(
            yaml_fast.safe_load(template["pod-template.yaml"]), "pod-template.yaml"
        )
    else:
        pod = docs["Deployment", name]["spec"]["template"]
    (container,) = pod["spec"]["containers"]
    return container


def _sports_image(container: dict) -> str:
    [value] = [e["value"] for e in container["env"] if e["name"] == "SPORTS_IMAGE"]
    return value


def test_the_task_pods_name_the_schedulers_image_and_the_sports_image_at_ghcr():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    task, scheduler = _container("task-pod"), _container("airflow-scheduler")
    assert scheduler["image"].startswith(f"{GHCR}/airflow:sha-"), scheduler["image"]
    assert task["image"] == scheduler["image"]
    # The dag-processor parses the DAGs, so its env decides the image a task asks for.
    sports = _sports_image(_container("airflow-dag-processor"))
    assert sports.startswith(f"{GHCR}/sports:sha-"), sports
    assert _sports_image(task) == sports


def test_the_ghcr_pull_host_variable_is_the_renderers_ghcr_host():
    assert shared_vars()["k8s_ghcr_pull_host"] == GHCR


def test_the_sports_image_copies_every_dbt_project_file_to_its_directory():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    dockerfile = rendered_build_text("airflow", "Dockerfile-sports.j2")
    copies = re.findall(r"cp -L ([^&]+?) (/opt/sports-dbt/\S*)", dockerfile)
    placed = {
        f"{target.removeprefix('/opt/sports-dbt/')}{name}"
        for names, target in copies
        for name in names.split()
    }
    project = {
        str(path.relative_to(DBT_PROJECT))
        for path in DBT_PROJECT.rglob("*")
        if path.is_file()
    }

    assert "models/marts/team_week_epa.sql" in project
    assert placed == project
