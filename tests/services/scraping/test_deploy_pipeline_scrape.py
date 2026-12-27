"""observability's `deploy-pipeline` scrape job targets the Service monitor-bridge renders.

The job is hand-written in `prometheus.yml.j2` with a literal port, because observability
cannot read `monitor_bridge_deploy_pipeline_port` (role defaults do not cross the deploy play's
include_role loop), and a `metrics` item on monitor-bridge's entry would widen every deploy of
that entry to each role reading the field. These guards render both sides and hold them equal,
so a port moved in one role alone fails here rather than as `up == 0` in production.

Run: uv run pytest tests/services/scraping/test_deploy_pipeline_scrape.py
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from _prometheus_jobs import scrape_jobs

JOB = "deploy-pipeline"


def scrape_job() -> dict:
    return scrape_jobs()[JOB]


def service_address(service: dict) -> str:
    """The in-cluster `<name>.<namespace>.svc:<port>` of a rendered Service's `metrics` port."""
    [port] = [p for p in service["spec"]["ports"] if p.get("name") == "metrics"]
    meta = service["metadata"]
    return "%s.%s.svc:%s" % (meta["name"], meta["namespace"], port["port"])


def bridge_service() -> dict:
    return as_object(
        yaml_fast.safe_load(render_role_template("monitor-bridge", "service.yaml")),
        "monitor-bridge service.yaml",
    )


def test_the_job_targets_monitor_bridges_metrics_service():
    [static] = scrape_job()["static_configs"]
    assert static["targets"] == [service_address(bridge_service())]


def test_the_job_carries_no_origin_label():
    """No `origin`, so the job's `up` series stays out of `ScrapeTargetsMissing`'s server floor.

    That rule floors `up{origin="daniel-server"}` at 1 and `up{origin!="daniel-server"}` at 3,
    and a job carrying the first origin would add a series to that count and weaken its floor.
    The label does not decide whether a failed scrape alerts. `ScrapeTargetDown` selects by
    `job` and ignores `origin`, as the DeployPipelineExporterAbsent rule's `up == 1` conjunct
    assumes.
    """
    [static] = scrape_job()["static_configs"]
    assert "origin" not in static.get("labels", {})
