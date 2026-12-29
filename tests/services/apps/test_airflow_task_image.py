"""Airflow's task pods run the scheduler's image at GHCR, and that image holds dbt.

The pod template is ConfigMap text, so the role writes the ref into it
(`k8s/roles/airflow/builder.py:pod_template_configmap`). dbt has a venv of its own in the image
(`k8s/roles/airflow/templates/Dockerfile.j2`).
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


def test_the_task_pods_name_the_schedulers_image_at_ghcr():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    task, scheduler = _container("task-pod"), _container("airflow-scheduler")
    assert scheduler["image"].startswith(f"{GHCR}/airflow:sha-"), scheduler["image"]
    assert task["image"] == scheduler["image"]


def test_the_ghcr_pull_host_variable_is_the_renderers_ghcr_host():
    assert shared_vars()["k8s_ghcr_pull_host"] == GHCR


def test_the_image_copies_every_dbt_project_file_to_its_directory():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    dockerfile = rendered_build_text("airflow", "Dockerfile.j2")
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


def test_dbt_installs_before_the_build_context_is_copied():
    """After the COPY, every DAG edit would ship dbt's layer to every Airflow pod again."""
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    dockerfile = rendered_build_text("airflow", "Dockerfile.j2")

    assert dockerfile.index("/opt/dbt/bin/pip install") < dockerfile.index("COPY ")
