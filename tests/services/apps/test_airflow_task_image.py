"""Airflow's task pods run the scheduler's image at GHCR, and that image holds dbt.

The pod template is ConfigMap text, so the role writes the ref into it
(`k8s/roles/airflow/builder.py:pod_template_configmap`). dbt has a venv of its own in the image
(`k8s/roles/airflow/templates/Dockerfile.j2`).
"""

from _k8s_render import rendered_build_text, rendered_role_docs
from lib import yaml_fast
from lib.estate import shared_vars
from lib.git import tracked_matching
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES, REPO
from renderer.builders.image_context import context_data
from renderer.renderer_lib import task_inputs
from renderer.renderer_lib.images import GHCR

FILES = K8S_ROLES / "airflow" / "files"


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
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: three Deployments, DAGs baked into the image, three additive fences
    task, scheduler = _container("task-pod"), _container("airflow-scheduler")
    assert scheduler["image"].startswith(f"{GHCR}/airflow:sha-"), scheduler["image"]
    assert task["image"] == scheduler["image"]


def test_the_scheduler_parses_the_dags_once_after_it_migrates():
    (scheduler,) = [
        doc
        for _role, _tpl, doc in rendered_role_docs("airflow")
        if doc["kind"] == "Deployment"
        and doc["metadata"]["name"] == "airflow-scheduler"
    ]
    migrate, parse = scheduler["spec"]["template"]["spec"]["initContainers"]

    assert migrate["args"] == ["airflow", "db", "migrate"]
    assert parse["args"] == ["airflow", "dag-processor", "--num-runs", "1"]
    env = {e["name"]: e.get("value") for e in parse["env"]}
    assert env["AIRFLOW__SCHEDULER__PARSING_CLEANUP_INTERVAL"] == "0"


def test_the_ghcr_pull_host_variable_is_the_renderers_ghcr_host():
    assert shared_vars()["k8s_ghcr_pull_host"] == GHCR


def test_the_build_context_holds_every_tracked_dag_and_dbt_file():
    """A folder source takes known file types alone, so a new type would be left out unsaid."""
    # fact: k8s/roles/airflow/CLAUDE.md#The image takes the `dags` and `dbt` folders whole; the builder holds the shared env
    role = K8S_ROLES / "airflow"
    (site,) = task_inputs.image_builder_sites(role)
    context = context_data(task_inputs.site_variables(site, {"role_path": str(role)}))
    tracked = {
        path.relative_to(FILES).as_posix()
        for folder in ("dags", "dbt")
        for path in tracked_matching(
            REPO, f"{(FILES / folder).relative_to(REPO).as_posix()}/**/*"
        )
    }
    assert "dbt/models/marts/team_week_epa.sql" in tracked
    # The one hidden file, which the Dockerfile names on its own.
    tracked.remove("dags/.airflowignore")

    assert tracked <= set(context), sorted(tracked - set(context))


def test_dbt_installs_before_the_build_context_is_copied():
    """After the COPY, every DAG edit would ship dbt's layer to every Airflow pod again."""
    # fact: k8s/roles/airflow/CLAUDE.md#How the role is built: three Deployments, DAGs baked into the image, three additive fences
    dockerfile = rendered_build_text("airflow", "Dockerfile.j2")

    assert dockerfile.index("/opt/dbt/bin/pip install") < dockerfile.index("COPY ")
