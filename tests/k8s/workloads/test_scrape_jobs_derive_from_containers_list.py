"""A plain exporter's scrape job renders from the `metrics` item on its containers_list entry.

An exporter's port is declared once, as a `metrics` item, and both the scrape job
(`scrape_jobs`) and the owning role's Service (`metrics_port`) read it.
A job that stays hand-written for its auth reads its entry's own `port` through `entry_port`.
`template_filters/scrape_jobs.py` documents the item's keys.
"""

import copy

import pytest
from lib.guard_jinja_env import FilterError, repo_filters

from _k8s_render import host_context, render_pod_env, render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from renderer.template_filters.scrape_jobs import metrics_port, scrape_jobs

# Each must still render from an entry, so a dropped `metrics` item fails here.
_DERIVED = {
    "crowdsec",
    "crowdsec-jobs",
    "autofix-bridge",
    "traefik-k8s",
    "speedtest",
    "pihole",
    "loki-homelab",
    "nut",
    "monitor-bridge",
    "qui",
}


def _scrape_targets(prometheus_text: str) -> dict[str, list[str]]:
    return {
        job["job_name"]: [
            t for sc in job.get("static_configs", []) for t in sc["targets"]
        ]
        for job in _scrape_configs(prometheus_text).values()
    }


def _scrape_configs(prometheus_text: str) -> dict[str, dict]:
    docs: list[dict] = [
        as_object(d, "prometheus.yaml")
        for d in yaml_fast.safe_load_all(prometheus_text)
        if d
    ]
    doc = next(d for d in docs if d.get("kind") == "ConfigMap")
    prometheus: dict = as_object(
        yaml_fast.safe_load(doc["data"]["prometheus.yml"]), "prometheus.yml"
    )
    return {job["job_name"]: job for job in prometheus["scrape_configs"]}


def _service_ports(text: str) -> list[int]:
    docs: list[dict] = [
        as_object(doc, "services.yaml") for doc in yaml_fast.safe_load_all(text) if doc
    ]
    return [
        port["port"]
        for doc in docs
        if doc.get("kind") == "Service"
        for port in doc["spec"]["ports"]
    ]


def test_every_metrics_item_renders_as_a_scrape_job():
    ctx = host_context()
    derived = scrape_jobs(ctx["services"], ctx["k8s_namespace"])
    assert {job["job"] for job in derived} == _DERIVED
    rendered = _scrape_targets(render_role_template("observability", "prometheus.yaml"))
    for job in derived:
        assert rendered.get(job["job"]) == [job["target"]], job


@pytest.mark.parametrize(
    ("entry_name", "job", "listener"),
    [
        ("pihole-exporter", "pihole", None),
        ("nut-exporter", "nut", None),
        ("monitor-bridge", "monitor-bridge", "CHECK_EXPORTER_PORT"),
    ],
)
def test_the_scrape_target_and_the_service_read_one_port(entry_name, job, listener):
    """Moving the port on the item moves each half; a copy left in any one fails here.

    `listener` is the env var the process reads its port from, where the pod takes it that way.
    """
    entries = copy.deepcopy(host_context()["services"])
    entry = next(e for e in entries if e["name"] == entry_name)
    (item,) = entry["metrics"]
    old, item["port"] = item.get("port", entry.get("port")), 9999
    assert old not in (None, 9999)
    overrides = {"services": entries}
    targets = _scrape_targets(
        render_role_template("observability", "prometheus.yaml", overrides)
    )
    ports = _service_ports(render_role_template(entry_name, "service.yaml", overrides))
    assert targets[job] == [f"{entry_name}.homelab.svc:9999"]
    assert 9999 in ports
    assert old not in ports
    if listener:
        assert render_pod_env(entry_name, overrides)[listener] == "9999"


def test_the_nut_job_renders_its_path_and_params_from_the_item():
    job = _scrape_configs(render_role_template("observability", "prometheus.yaml"))[
        "nut"
    ]
    assert job["metrics_path"] == "/ups_metrics"
    # The item's value is a template; a params block left unresolved would read `{{`.
    assert job["params"] == {"ups": ["apc-ups"]}


def _kept(job: dict, label: str) -> str:
    """The regex of the job's one relabel rule that keeps targets on `label`."""
    (rule,) = [
        r
        for r in job["relabel_configs"]
        if r["source_labels"] == [label] and r.get("action") == "keep"
    ]
    return rule["regex"]


@pytest.mark.parametrize(
    ("entry_name", "job_name", "manifest"),
    [
        ("smartctl-exporter", "smartctl", "daemonset.yaml"),
        ("game-stats", "valheim-stats", "deployment-valheim.yaml"),
    ],
)
def test_a_pod_discovered_job_and_its_exporter_read_one_port(
    entry_name, job_name, manifest
):
    """The job discovers pods, so its port lives in a relabel regex, not in a target."""
    entries = copy.deepcopy(host_context()["services"])
    entry = next(e for e in entries if e["name"] == entry_name)
    old, entry["port"] = entry["port"], 9999
    assert old != 9999
    overrides = {"services": entries}
    prometheus = render_role_template("observability", "prometheus.yaml", overrides)
    job = _scrape_configs(prometheus)[job_name]
    assert "static_configs" not in job
    assert _kept(job, "__meta_kubernetes_pod_container_port_number") == "9999"
    assert str(old) not in prometheus
    workloads: list[dict] = [
        as_object(doc, manifest)
        for doc in yaml_fast.safe_load_all(
            render_role_template(entry_name, manifest, overrides)
        )
        if doc
    ]
    (workload,) = workloads
    pod = workload["spec"]["template"]
    assert pod["metadata"]["labels"]["app"] == _kept(
        job, "__meta_kubernetes_pod_label_app"
    )
    (exporter,) = pod["spec"]["containers"]
    assert [p["containerPort"] for p in exporter["ports"]] == [9999]


def test_the_smartctl_exporter_listens_on_its_entrys_port():
    entries = copy.deepcopy(host_context()["services"])
    next(e for e in entries if e["name"] == "smartctl-exporter")["port"] = 9999
    overrides = {"services": entries}
    daemonset = render_role_template("smartctl-exporter", "daemonset.yaml", overrides)
    daemonsets: list[dict] = [
        as_object(doc, "daemonset.yaml")
        for doc in yaml_fast.safe_load_all(daemonset)
        if doc
    ]
    (exporter,) = next(doc for doc in daemonsets if doc.get("kind") == "DaemonSet")[
        "spec"
    ]["template"]["spec"]["containers"]
    assert "--web.listen-address=:9999" in exporter["args"]
    assert exporter["readinessProbe"]["tcpSocket"]["port"] == 9999


def test_a_metrics_item_takes_its_own_service_and_port_over_the_entrys():
    entries = [
        {"name": "speedtest", "port": 80, "metrics": [{"job": "speedtest"}]},
        {
            "name": "traefik",
            "port": 443,
            "metrics": [{"job": "edge", "service": "traefik-metrics", "port": 8080}],
        },
    ]
    assert scrape_jobs(entries, "ns") == [
        {"job": "speedtest", "target": "speedtest.ns.svc:80"},
        {"job": "edge", "target": "traefik-metrics.ns.svc:8080"},
    ]
    assert metrics_port(entries, "speedtest") == 80
    assert metrics_port(entries, "edge") == 8080


@pytest.mark.parametrize(
    ("items", "match"),
    [
        ([{"job": "x", "port": 1, "basic_auth": {}}], "basic_auth"),
        ([{"job": "x", "port": 1, "params": {"ups": "apc-ups"}}], "list of strings"),
        ([{"job": "x", "port": 1, "params": {"ups": [1]}}], "list of strings"),
        ([{"job": "x", "port": 1, "params": ["ups"]}], "list of strings"),
        ([{"job": "x", "port": 1}, {"job": "x", "port": 2}], "declared by both"),
    ],
    ids=["unknown-key", "params-string", "params-number", "params-list", "job-twice"],
)
def test_scrape_jobs_is_flagged_on_an_item_a_plain_job_cannot_carry(items, match):
    with pytest.raises(ValueError, match=match):
        scrape_jobs([{"name": "a", "metrics": items}], "ns")


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("entry_port", ([{"name": "a", "port": 1}], "b")),
        ("entry_port", ([{"name": "a"}], "a")),
        ("metrics_port", ([{"name": "a", "port": 1}], "no-such-job")),
        ("scrape_jobs", ([{"name": "a", "metrics": "bogus"}], "ns")),
    ],
    ids=["entry-missing", "entry-without-a-port", "job-missing", "metrics-malformed"],
)
def test_a_refusal_is_a_filter_error_named_for_its_filter(name, args):
    """A render failure names the filter that refused, through the filter Ansible calls."""
    with pytest.raises(FilterError) as caught:
        repo_filters()[name](*args)
    assert str(caught.value).startswith(f"{name}: "), str(caught.value)
