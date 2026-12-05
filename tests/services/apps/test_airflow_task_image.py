"""Airflow's task pods run the scheduler's image, at its GHCR ref.

The pod template is ConfigMap text, so the role writes the ref into it
(`k8s/roles/airflow/defaults/main.yml:airflow_k8s_image`).
"""

from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from renderer.renderer_lib.images import GHCR


def _airflow_docs():
    return [doc for role, _, doc in rendered_docs() if role == "airflow"]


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
