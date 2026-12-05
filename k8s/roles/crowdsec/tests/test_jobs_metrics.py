"""The crowdsec-jobs sidecar exports each job's verdict, and the rules read it.

`scripts/lib/check_exporter.py` serves `homelab_check_*` gauges for the three jobs that export a
verdict (M6 batch B6b). The first tests drive the sidecar's exposition and `run_job`'s export.
The rest hold the three places that must agree on the port and on the job tags: the scrape job,
the pod and the NetworkPolicy, and the rules' `check` literals.

Run: uv run pytest k8s/roles/crowdsec/tests/test_jobs_metrics.py
"""

import re
import subprocess

import crowdsec_jobs as cj
import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object, as_object_list

RULES = K8S_ROLES / "observability" / "files" / "rules" / "pod-producers.yaml"
PUSHING = {job.tag: job for job in cj.JOBS if job.exports}


def _samples(body: bytes) -> dict[str, float]:
    """`name{labels}` to value for each sample line of an exposition body."""
    return {
        line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
        for line in body.decode().splitlines()
        if line and not line.startswith("#")
    }


def test_the_three_pushing_jobs_are_exported_and_the_bouncer_prune_is_not():
    assert set(PUSHING) == {
        "crowdsec-remote-allowlist",
        "crowdsec-appsec-verify",
        "crowdsec-home-allowlist",
    }
    assert set(cj.EXPOSITION._deadlines) == set(PUSHING)


def test_a_deadline_is_three_periods_of_its_job():
    samples = _samples(cj.EXPOSITION.body())
    assert (
        samples['homelab_check_deadline_seconds{check="crowdsec-appsec-verify"}']
        == 2700
    )
    assert (
        samples['homelab_check_deadline_seconds{check="crowdsec-remote-allowlist"}']
        == 900
    )


def _run(job_tag: str, returncode: int) -> list[tuple]:

    recorded = []
    cj.run_job(
        cj.JOBS[[j.tag for j in cj.JOBS].index(job_tag)],
        runner=lambda argv, **kw: subprocess.CompletedProcess(argv, returncode, "x\n"),
        out=lambda line: None,
        export=lambda tag, ok, now: recorded.append((tag, ok)),
    )
    return recorded


def test_a_failed_run_exports_zero_and_a_clean_run_exports_one():
    assert _run("crowdsec-appsec-verify", 1) == [("crowdsec-appsec-verify", False)]
    assert _run("crowdsec-remote-allowlist", 0) == [("crowdsec-remote-allowlist", True)]


def test_a_job_that_does_not_export_exports_nothing():
    assert _run("crowdsec-bouncer-prune", 1) == []


@pytest.fixture(scope="module")
def pod():
    deployments: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("crowdsec", "deployment.yaml.j2")
            )
        ),
        "crowdsec deployment.yaml",
    )
    [deployment] = deployments
    return deployment["spec"]["template"]["spec"]


def _port() -> int:
    """The port of the rendered `crowdsec-jobs` scrape job, which the inventory's item sets."""
    text = render_role_template("observability", "prometheus.yaml.j2")
    docs: list[dict] = [
        as_object(doc, "prometheus.yaml")
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    configmap = next(doc for doc in docs if doc.get("kind") == "ConfigMap")
    config: dict = as_object(
        yaml_fast.safe_load(configmap["data"]["prometheus.yml"]), "prometheus.yml"
    )
    [job] = [j for j in config["scrape_configs"] if j["job_name"] == "crowdsec-jobs"]
    [static] = job["static_configs"]
    [target] = static["targets"]
    host, _, port = target.rpartition(":")
    assert host == "crowdsec.homelab.svc"
    return int(port)


def test_the_sidecar_listens_where_the_scrape_job_and_the_service_point(pod):
    [sidecar] = [c for c in pod["containers"] if c["name"] == "crowdsec-jobs"]
    env = {e["name"]: e.get("value") for e in sidecar["env"]}
    assert int(env["JOBS_METRICS_PORT"]) == _port()
    [declared] = sidecar["ports"]
    assert declared == {"name": "jobs-metrics", "containerPort": _port()}
    services: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(render_role_template("crowdsec", "service.yaml.j2"))
        ),
        "crowdsec service.yaml",
    )
    [service] = services
    [exposed] = [p for p in service["spec"]["ports"] if p["name"] == "jobs-metrics"]
    assert (exposed["port"], exposed["targetPort"]) == (_port(), "jobs-metrics")


def test_prometheus_may_reach_the_sidecar_port():
    docs: list[dict] = [
        as_object(doc, "networkpolicy-crowdsec.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("netpol-baseline", "networkpolicy-crowdsec.yaml.j2")
        )
        if doc
    ]
    ports = {
        p["port"]
        for doc in docs
        for rule in doc["spec"]["ingress"]
        for source in rule.get("from", [])
        if source.get("podSelector", {}).get("matchLabels") == {"app": "prometheus"}
        for p in rule["ports"]
    }
    assert _port() in ports


def _rule_checks(text: str) -> set[str]:
    """Every `check="..."` literal in the sidecar's failed rules."""
    return set(re.findall(r'check="([a-z-]+)"', text))


def test_the_rules_name_exactly_the_jobs_the_sidecar_exports():
    assert _rule_checks(RULES.read_text()) == set(PUSHING)


def test_a_misspelt_check_literal_is_flagged():
    text = RULES.read_text().replace(
        'check="crowdsec-appsec-verify"', 'check="crowdsec-appsec-verfy"'
    )
    assert _rule_checks(text) != set(PUSHING)
