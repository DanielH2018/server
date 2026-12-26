"""The scrape jobs of the `prometheus.yml` observability renders."""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def scrape_jobs(services: list[dict] | None = None) -> dict[str, dict]:
    """Every rendered scrape job by name, with `services` in place of the cluster's if given.

    The config is a string inside its ConfigMap, so a broken one renders and applies cleanly.
    """
    overrides = {"services": services} if services else None
    text = render_role_template("observability", "prometheus.yaml", overrides)
    docs: list[dict] = [
        as_object(doc, "prometheus.yaml")
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    [configmap] = [doc for doc in docs if doc["kind"] == "ConfigMap"]
    config: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["prometheus.yml"]), "prometheus.yml"
    )
    return {job["job_name"]: job for job in config["scrape_configs"]}


def job_targets(job: str, services: list[dict] | None = None) -> dict[str, dict]:
    """A job's static targets, each mapped to its labels, in render order."""
    return {
        target: item["labels"]
        for item in scrape_jobs(services)[job]["static_configs"]
        for target in item["targets"]
    }
