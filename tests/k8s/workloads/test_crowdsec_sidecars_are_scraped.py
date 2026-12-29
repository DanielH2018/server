"""Every CrowdSec pod sidecar logs in to the LAPI and is scraped by Prometheus.

`crowdsec_k8s_sidecar_agents` in the shared vars maps each host app to the LAPI machine its agent
logs in as, and roles that cannot see each other's defaults derive from it. Four parts have to
hold together per sidecar, and each fails silently on its own:

- The sidecar logs in as its mapped machine.
- The LAPI pod's `lapi-register` init container registers that machine.
- The scrape job selects the sidecar. Pod-role SD emits one target per DECLARED containerPort, so
  the job keeps pods by their `app` label on port 6060.
- The sidecar declares that port. Without it the keep matches nothing, and the job discovers zero
  targets.
"""

import re

import pytest
from _k8s_render import host_context, rendered_docs, rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object

SIDECAR = "crowdsec-agent"
METRICS_PORT = 6060

SIDECAR_APPS = ("traefik", "authelia")


def the_job_keeps_the_pod_on_its_metrics_port(job, app):
    """True when the job's relabel chain keeps `app: <app>` pods on the metrics port."""
    if job is None:
        return False
    keeps = {
        (tuple(r.get("source_labels") or ()), str(r.get("regex")))
        for r in job.get("relabel_configs") or []
        if r.get("action") == "keep"
    }
    return {
        (("__meta_kubernetes_pod_label_app",), app),
        (("__meta_kubernetes_pod_container_port_number",), str(METRICS_PORT)),
    } <= keeps


def the_container_declares_the_port(container, port):
    """True when the container declares `port` — what makes pod SD emit a target for it."""
    return port in {
        p.get("containerPort") for p in (container or {}).get("ports") or []
    }


def test_a_job_pointed_at_another_pod_is_flagged():
    """A sidecar job with the app regex left pointing at the engine pod."""
    engine_shaped = {
        "job_name": "crowdsec-traefik-agent",
        "relabel_configs": [
            {
                "source_labels": ["__meta_kubernetes_pod_label_app"],
                "regex": "crowdsec",
                "action": "keep",
            },
            {
                "source_labels": ["__meta_kubernetes_pod_container_port_number"],
                "regex": "6060",
                "action": "keep",
            },
        ],
    }
    assert not the_job_keeps_the_pod_on_its_metrics_port(engine_shaped, "traefik")
    assert not the_job_keeps_the_pod_on_its_metrics_port(engine_shaped, "authelia")
    assert not the_job_keeps_the_pod_on_its_metrics_port(None, "traefik")
    assert the_job_keeps_the_pod_on_its_metrics_port(engine_shaped, "crowdsec")


def test_a_sidecar_declaring_no_port_is_flagged():
    """A sidecar container with volumeMounts and probes and no `ports`."""
    assert not the_container_declares_the_port(
        {"name": SIDECAR, "volumeMounts": []}, METRICS_PORT
    )
    assert not the_container_declares_the_port(
        {"name": SIDECAR, "ports": [{"containerPort": 8080}]}, METRICS_PORT
    )
    assert the_container_declares_the_port(
        {"name": SIDECAR, "ports": [{"containerPort": METRICS_PORT}]}, METRICS_PORT
    )


def _rendered():
    """The scrape jobs and each pod's sidecar container."""
    jobs = None
    sidecars = {}
    for role, template, doc in rendered_docs():
        if not isinstance(doc, dict):
            continue
        if (
            role == "observability"
            and template == "prometheus.yaml"
            and doc.get("kind") == "ConfigMap"
        ):
            prometheus: dict = as_object(
                yaml_fast.safe_load(doc["data"]["prometheus.yml"]), "prometheus.yml"
            )
            jobs = prometheus["scrape_configs"]
        elif doc.get("kind") == "Deployment":
            for container in doc["spec"]["template"]["spec"]["containers"]:
                if container.get("name") == SIDECAR:
                    sidecars[role] = container
    return jobs, sidecars


def test_every_subject_this_guard_reads_is_still_there():
    """The map, the rendered sidecars and the `-agent` scrape jobs name the same apps."""
    jobs, sidecars = _rendered()
    apps = set(SIDECAR_APPS)
    assert set(host_context()["crowdsec_k8s_sidecar_agents"]) == apps
    assert set(sidecars) == apps
    names = {j["job_name"] for j in jobs or [] if j["job_name"].endswith("-agent")}
    assert names == {f"crowdsec-{app}-agent" for app in apps}


def test_each_sidecar_logs_in_as_its_mapped_machine():
    _, sidecars = _rendered()
    usernames = {
        role: next(e["value"] for e in c["env"] if e["name"] == "AGENT_USERNAME")
        for role, c in sidecars.items()
    }
    assert usernames == host_context()["crowdsec_k8s_sidecar_agents"]


def test_the_lapi_register_init_registers_every_mapped_machine():
    [script] = [
        init["command"][-1]
        for _role, _template, doc in rendered_role_docs("crowdsec")
        if doc.get("kind") == "Deployment"
        for init in doc["spec"]["template"]["spec"]["initContainers"]
        if init["name"] == "lapi-register"
    ]
    [machines] = re.findall(r"^for machine in (.+); do$", script, re.MULTILINE)
    agents = host_context()["crowdsec_k8s_sidecar_agents"]
    assert set(agents.values()) <= set(machines.split())


@pytest.mark.parametrize("app", SIDECAR_APPS)
def test_each_sidecar_has_a_scrape_job_of_its_own(app):
    jobs, _ = _rendered()
    [job] = [j for j in jobs or [] if j["job_name"] == f"crowdsec-{app}-agent"]
    assert the_job_keeps_the_pod_on_its_metrics_port(job, app)


@pytest.mark.parametrize("app", SIDECAR_APPS)
def test_each_sidecar_declares_the_port_its_job_keeps_on(app):
    _, sidecars = _rendered()
    assert the_container_declares_the_port(sidecars.get(app), METRICS_PORT)
