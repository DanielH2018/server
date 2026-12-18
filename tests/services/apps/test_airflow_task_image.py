"""Airflow's task pods run the scheduler's image, or the sports image a task selects, at GHCR.

The pod template is ConfigMap text, so the role writes the ref into it
(`k8s/roles/airflow/defaults/main.yml:airflow_k8s_image`). A task that needs dbt selects the
sports image through its `executor_config`, which reads the ref from `SPORTS_IMAGE`.
"""

import re

from _k8s_render import rendered_build_text, rendered_role_docs
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.images import GHCR, render_images
from renderer.shadow_diff import stub_vars

DBT_PROJECT = K8S_ROLES / "airflow" / "files" / "dbt"


def _airflow_docs():
    return [doc for _, _, doc in rendered_role_docs("airflow")]


def test_the_task_pod_template_names_the_schedulers_image_at_ghcr():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    docs = _airflow_docs()
    scheduler = next(
        d
        for d in docs
        if d.get("kind") == "Deployment"
        and d["metadata"]["name"] == "airflow-scheduler"
    )
    template = next(
        d
        for d in docs
        if d.get("kind") == "ConfigMap"
        and d["metadata"]["name"] == "airflow-pod-template"
    )
    scheduler_image = scheduler["spec"]["template"]["spec"]["containers"][0]["image"]
    pod: dict = as_object(
        yaml_fast.safe_load(template["data"]["pod-template.yaml"]), "pod-template.yaml"
    )
    (base,) = pod["spec"]["containers"]

    assert scheduler_image.startswith(f"{GHCR}/airflow:sha-"), scheduler_image
    assert base["image"] == scheduler_image


def test_the_ghcr_pull_host_variable_is_the_renderers_ghcr_host():
    group_vars = shared_vars()

    assert group_vars["k8s_ghcr_pull_host"] == GHCR


def _env(container: dict) -> dict[str, str]:
    return {e["name"]: e["value"] for e in container["env"] if "value" in e}


def test_the_dag_processor_and_task_pods_name_the_sports_image_at_ghcr():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    docs = _airflow_docs()
    processor = next(
        d
        for d in docs
        if d.get("kind") == "Deployment"
        and d["metadata"]["name"] == "airflow-dag-processor"
    )
    template = next(
        d
        for d in docs
        if d.get("kind") == "ConfigMap"
        and d["metadata"]["name"] == "airflow-pod-template"
    )
    pod: dict = as_object(
        yaml_fast.safe_load(template["data"]["pod-template.yaml"]), "pod-template.yaml"
    )
    (processor_container,) = processor["spec"]["template"]["spec"]["containers"]
    (base,) = pod["spec"]["containers"]

    sports = _env(processor_container)["SPORTS_IMAGE"]
    assert sports.startswith(f"{GHCR}/sports:sha-"), sports
    assert _env(base)["SPORTS_IMAGE"] == sports


def test_the_sports_image_bakes_every_file_the_airflow_image_does():
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: four Deployments, DAGs baked into the image, three additive fences
    images = render_images(stub_vars(), tags=["airflow"])
    airflow, sports = images["airflow"].data, images["sports"].data

    assert sports["Dockerfile"].startswith(airflow["Dockerfile"])
    assert {
        k: v for k, v in airflow.items() if k != "Dockerfile"
    }.items() <= sports.items()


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
