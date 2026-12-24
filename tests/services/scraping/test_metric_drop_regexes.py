#!/usr/bin/env python3
"""A `metric_relabel_configs` drop that stops matching is SILENT.

Prometheus does not warn about a regex that matches nothing, and it does not warn about one
that matches too much either. Both failures look identical from the outside — the config loads,
the targets go up, the boards render. The only visible difference is a series count nobody is
watching, weeks later.

So each drop rule here is pinned by a pair: a name it MUST drop, and a name it MUST NOT. A rule
that fires on everything and a rule that fires on nothing are indistinguishable from the passing
side alone, which is why neither half is sufficient by itself.

The MUST NOT cases are not hypothetical. `container_memory_failcnt` is a live cross-estate
signal that monitor-bridge reads (check.py:377) and it sits one prefix away from
`container_memory_failures_total`, which this config drops. Any `container_memory_fail.*`
spelling would take both.

Run: uv run pytest tests/services/scraping/test_metric_drop_regexes.py
"""

import re
import sys as _sys

import pytest
from _helpers import REPO as _REPO

_sys.path.insert(0, str(_REPO / "scripts" / "validate"))

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import rendered_docs


def _scrape_jobs():
    """Every scrape job out of the rendered prometheus ConfigMap, by job_name.

    Parsed from the EMBEDDED prometheus.yml rather than the manifest, because the manifest only
    ever sees it as an opaque block scalar — a broken inner config renders and applies cleanly.
    """
    for role, template, doc in rendered_docs():
        if role != "observability" or template != "prometheus.yaml":
            continue
        if not isinstance(doc, dict) or doc.get("kind") != "ConfigMap":
            continue
        config: dict = as_object(
            yaml_fast.safe_load(doc["data"]["prometheus.yml"]), "prometheus.yml"
        )
        return {job["job_name"]: job for job in config["scrape_configs"]}
    pytest.fail("no prometheus ConfigMap rendered — this guard is watching nothing")


def _drop_regexes(job):
    """The compiled drop regexes on a job, anchored the way Prometheus anchors them."""
    rules = job.get("metric_relabel_configs") or []
    return [
        re.compile(f"^(?:{rule['regex']})$")
        for rule in rules
        if rule.get("action") == "drop"
    ]


def _drops(job_name: str, metric: str) -> bool:
    job = _scrape_jobs()[job_name]
    return any(pattern.match(metric) for pattern in _drop_regexes(job))


# (job, metric) pairs the config must keep dropping.
MUST_DROP = [
    ("kubernetes-cadvisor", "container_blkio_device_usage_total"),
    ("kubernetes-cadvisor", "container_tasks_state"),
    ("kubernetes-cadvisor", "container_memory_failures_total"),
    ("longhorn", "longhorn_rest_client_rate_limiter_latency_seconds_bucket"),
    ("longhorn", "longhorn_rest_client_request_latency_seconds_bucket"),
    ("longhorn", "longhorn_workqueue_queue_duration_seconds_bucket"),
    ("longhorn", "longhorn_workqueue_work_duration_seconds_bucket"),
    ("kube-state-metrics", "kube_replicaset_created"),
    ("kube-state-metrics", "kube_service_info"),
    ("kube-state-metrics", "kube_service_labels"),
    ("kube-state-metrics", "kube_service_deletion_timestamp"),
    ("kube-state-metrics", "kube_job_info"),
    ("kube-state-metrics", "kube_job_status_ready"),
    ("kube-state-metrics", "kube_cronjob_status_active"),
    ("flux", "gotk_reconcile_duration_seconds_bucket"),
    ("flux", "workqueue_queue_duration_seconds_bucket"),
    ("kubernetes-apiserver", "apiserver_watch_events_dispatch_duration_seconds_bucket"),
    ("kubernetes-apiserver", "apiserver_storage_list_duration_seconds_bucket"),
    (
        "kubernetes-apiserver",
        "apiserver_watch_cache_initialization_duration_seconds_bucket",
    ),
    ("kubernetes-kubelet", "apiserver_watch_events_dispatch_duration_seconds_bucket"),
]

# (job, metric, why it matters) — the half that catches a rule widened past its intent.
MUST_KEEP = [
    (
        "kubernetes-cadvisor",
        "container_memory_failcnt",
        "monitor-bridge reads it (check.py:377); one prefix from container_memory_failures_total",
    ),
    (
        "kubernetes-cadvisor",
        "container_cpu_usage_seconds_total",
        "queried by both cadvisor dashboards and homelab-mcp/files/app.py:305",
    ),
    (
        "kubernetes-cadvisor",
        "container_start_time_seconds",
        "monitor-bridge's restart arm reads it (check.py:1145)",
    ),
    (
        "kubernetes-cadvisor",
        "container_oom_events_total",
        "monitor-bridge reads it (check.py:1171)",
    ),
    (
        "longhorn",
        "longhorn_workqueue_work_duration_seconds_sum",
        "_sum and _count survive deliberately, so rates and averages stay available",
    ),
    (
        "longhorn",
        "longhorn_workqueue_work_duration_seconds_count",
        "_sum and _count survive deliberately, so rates and averages stay available",
    ),
    (
        "longhorn",
        "longhorn_volume_robustness",
        "the volume-state signal; 12 references in the repo",
    ),
    (
        "longhorn",
        "longhorn_disk_usage_bytes",
        "storage headroom; 5 references in the repo",
    ),
    (
        "kube-state-metrics",
        "kube_replicaset_owner",
        "the pod to Deployment hop in observability's files/rules/workload-service.yaml",
    ),
    (
        "kube-state-metrics",
        "kube_job_status_completion_time",
        "homelab:gate_job_duration_seconds in observability's files/rules/gate-jobs.yaml",
    ),
    (
        "kube-state-metrics",
        "kube_job_status_failed",
        "a gate Job's outcome; the pod count, beside kube_job_failed's condition",
    ),
    (
        "kube-state-metrics",
        "kube_job_failed",
        "K3sUpgradeJobFailed in observability's files/rules/k3s-upgrade.yaml reads the "
        "Failed condition (H6.1b); until then the family was dropped and the rule was inert",
    ),
    (
        "kube-state-metrics",
        "kube_cronjob_status_last_schedule_time",
        "KarakeepArchivePrunerFailed and LonghornSeedFailed in observability's "
        "files/rules/pods.yaml compare it with kube_cronjob_status_last_successful_time",
    ),
    (
        "kube-state-metrics",
        "kube_service_status_load_balancer_ingress",
        "MosquittoLanAddressNotPinned in observability's files/rules/k8s-services.yaml reads it",
    ),
    (
        "flux",
        "gotk_reconcile_duration_seconds_count",
        "_sum and _count survive the bucket drop, so reconcile rates stay available",
    ),
    (
        "flux",
        "controller_runtime_reconcile_errors_total",
        "a counter one family from the dropped histograms; a widened regex would take it",
    ),
    (
        "kubernetes-apiserver",
        "etcd_request_duration_seconds_bucket",
        "kept by decision: etcd write latency is what the control-plane scrape exists for",
    ),
    (
        "kubernetes-apiserver",
        "apiserver_watch_events_dispatch_duration_seconds_count",
        "_sum and _count survive the bucket drop, so dispatch rates stay available",
    ),
]


@pytest.mark.parametrize("job,metric", MUST_DROP)
def test_the_drop_rule_still_matches_what_it_was_added_for(job, metric):
    assert _drops(job, metric), (
        f"{metric} is no longer dropped on job {job}. The rule was added to remove it; if it "
        "stopped matching, the series are silently back and nothing else reports that."
    )


@pytest.mark.parametrize("job,metric,why", MUST_KEEP)
def test_the_drop_rule_does_not_reach_a_metric_something_reads(job, metric, why):
    assert not _drops(job, metric), (
        f"{metric} is now dropped on job {job}, and it must not be — {why}. A drop regex was "
        "widened past the families it was written for."
    )


def test_the_longhorn_drop_is_separate_from_the_control_plane_macro():
    """The macro's families are UNPREFIXED and belong to the kubelet job.

    Folding the longhorn_-prefixed twins into control_plane_bucket_drop() would apply the
    longhorn job's decision to the kubelet job by a route neither job's reader would expect.
    """
    jobs = _scrape_jobs()

    kubelet_regexes = [p.pattern for p in _drop_regexes(jobs["kubernetes-kubelet"])]

    assert kubelet_regexes, "the kubelet job lost its bucket drop entirely"
    assert not any("longhorn_" in pattern for pattern in kubelet_regexes), (
        "the control-plane bucket macro now names longhorn_ families, so it is being shared "
        "between two jobs that made the decision separately"
    )


def test_the_kubelet_family_all_scrapes_at_one_minute():
    """Every job in the family sets its own 1m interval, because the retention cap is on BYTES.

    kubelet-resource is in the family because it is a kubelet endpoint on the same node SD, and it emits
    container_* names that collide with the cadvisor job — so an interval mismatch here shows up
    as uneven sampling on series a consumer cannot tell apart.
    """
    jobs = _scrape_jobs()

    family = [
        "kube-state-metrics",
        "kubernetes-cadvisor",
        "kubernetes-kubelet",
        "kubernetes-kubelet-resource",
        "kubernetes-apiserver",
    ]

    inheriting = [name for name in family if "scrape_interval" not in jobs[name]]

    assert not inheriting, (
        f"{inheriting} inherit the 15s global. These are the largest series producers in the "
        "config and the retention cap is on BYTES — see the interval note at kube-state-metrics."
    )


def _kept(job_name: str, labels: dict[str, str]) -> bool:
    """Whether a series with `labels` survives the job's keep and drop rules, as Prometheus runs them.

    Prometheus joins `source_labels` with `separator` (default `;`) and anchors the regex; a
    label the series lacks reads as the empty string.
    """
    for rule in _scrape_jobs()[job_name].get("metric_relabel_configs") or []:
        action = rule.get("action", "replace")
        if action not in ("keep", "drop"):
            continue
        sources = rule.get("source_labels", [])
        value = rule.get("separator", ";").join(labels.get(s, "") for s in sources)
        matched = re.fullmatch(rule["regex"], value) is not None
        if (action == "drop") == matched:
            return False
    return True


SERVER = {"node_role_kubernetes_io_control_plane": "true"}


@pytest.mark.parametrize(
    "job,extra,name,kept",
    [
        ("kubernetes-apiserver", {}, "apiserver_request_total", True),
        ("kubernetes-apiserver", {}, "etcd_request_duration_seconds_bucket", True),
        ("kubernetes-apiserver", {}, "kubelet_volume_stats_capacity_bytes", False),
        ("kubernetes-apiserver", {}, "process_start_time_seconds", False),
        ("kubernetes-kubelet", SERVER, "apiserver_storage_size_bytes", False),
        ("kubernetes-kubelet", SERVER, "etcd_request_duration_seconds_bucket", False),
        ("kubernetes-kubelet", SERVER, "kubelet_volume_stats_capacity_bytes", True),
        ("kubernetes-kubelet", SERVER, "process_start_time_seconds", True),
        (
            "kubernetes-kubelet",
            {},
            "apiserver_client_certificate_expiration_seconds_count",
            True,
        ),
        ("kubernetes-kubelet", {}, "kubelet_volume_stats_capacity_bytes", True),
    ],
)
def test_the_server_node_registry_is_kept_once_across_the_two_jobs(
    job, extra, name, kept
):
    """The apiserver job keeps `apiserver_` and `etcd_`, the server's kubelet the rest.

    An agent node's kubelet carries no control-plane label, so it keeps its own `apiserver_`
    client series.
    """
    assert _kept(job, {"__name__": name, **extra}) is kept, (
        f"{name} on {job} with {extra or 'no node labels'} should be "
        f"{'kept' if kept else 'dropped'}"
    )
