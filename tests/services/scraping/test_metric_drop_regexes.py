#!/usr/bin/env python3
"""A `metric_relabel_configs` drop that stops matching is SILENT.

Prometheus does not warn about a regex that matches nothing, and it does not warn about one
that matches too much either. Both failures look identical from the outside — the config loads,
the targets go up, the boards render. The only visible difference is a series count nobody is
watching, weeks later.

So each drop rule here is pinned by a pair: a name it MUST drop, and a name it MUST NOT. A rule
that fires on everything and a rule that fires on nothing are indistinguishable from the passing
side alone, which is why neither half is sufficient by itself.

The MUST NOT cases are not hypothetical. `container_memory_failcnt` sits one prefix away
from `container_memory_failures_total`, which this config drops. Any `container_memory_fail.*`
spelling would take both.

Run: uv run pytest tests/services/scraping/test_metric_drop_regexes.py
"""

import re

import pytest
from _prometheus_jobs import scrape_jobs


def _drop_regexes(job):
    """The compiled drop regexes on a job, anchored the way Prometheus anchors them."""
    rules = job.get("metric_relabel_configs") or []
    return [
        re.compile(f"^(?:{rule['regex']})$")
        for rule in rules
        if rule.get("action") == "drop"
    ]


def _drops(job_name: str, metric: str) -> bool:
    job = scrape_jobs()[job_name]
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
    ("kube-state-metrics", "kube_replicaset_status_available_replicas"),
    ("kube-state-metrics", "kube_service_info"),
    ("kube-state-metrics", "kube_service_labels"),
    ("kube-state-metrics", "kube_service_deletion_timestamp"),
    ("kube-state-metrics", "kube_job_info"),
    ("kube-state-metrics", "kube_job_status_ready"),
    ("kube-state-metrics", "kube_cronjob_status_active"),
    ("flux", "gotk_reconcile_duration_seconds_bucket"),
    ("flux", "workqueue_queue_duration_seconds_bucket"),
    ("kubernetes-kubelet", "apiserver_storage_list_duration_seconds_bucket"),
    (
        "kubernetes-kubelet",
        "apiserver_watch_cache_initialization_duration_seconds_bucket",
    ),
    ("kubernetes-kubelet", "apiserver_watch_events_dispatch_duration_seconds_bucket"),
    ("pihole", "pihole_top_queries"),
    ("pihole", "pihole_top_ads"),
]

# (job, metric, why it matters) — the half that catches a rule widened past its intent.
MUST_KEEP = [
    (
        "pihole",
        "pihole_top_sources",
        "another family, one word from pihole_top_queries",
    ),
    (
        "kubernetes-cadvisor",
        "container_memory_failcnt",
        "another family, one prefix from container_memory_failures_total",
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
        "ZotTaggerStale and ConfigarrSyncStale in observability's files/rules read it",
    ),
    (
        "kube-state-metrics",
        "kube_job_status_failed",
        "ConfigarrSyncFailed reads the pod count, beside kube_job_failed's condition",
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
        "CronJobFailed in observability's files/rules/pods.yaml compares it with "
        "kube_cronjob_status_last_successful_time",
    ),
    (
        "kube-state-metrics",
        "kube_cronjob_created",
        "CronJobNeverScheduled and homelab:cronjob_service:info in observability's files/rules start from it",
    ),
    (
        "kube-state-metrics",
        "kube_cronjob_spec_suspend",
        "CronJobNeverScheduled in observability's files/rules/pods.yaml stays quiet on it",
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
        "kubernetes-kubelet",
        "etcd_request_duration_seconds_bucket",
        "kept by decision: etcd write latency is what the control-plane scrape exists for",
    ),
    (
        "kubernetes-kubelet",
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


def _kept(job_name: str, labels: dict[str, str]) -> bool:
    """Whether a series with `labels` survives the job's keep and drop rules, as Prometheus runs them.

    Prometheus joins `source_labels` with `separator` (default `;`) and anchors the regex; a
    label the series lacks reads as the empty string.
    """
    for rule in scrape_jobs()[job_name].get("metric_relabel_configs") or []:
        action = rule.get("action", "replace")
        if action not in ("keep", "drop"):
            continue
        sources = rule.get("source_labels", [])
        value = rule.get("separator", ";").join(labels.get(s, "") for s in sources)
        matched = re.fullmatch(rule["regex"], value) is not None
        if (action == "drop") == matched:
            return False
    return True


@pytest.mark.parametrize(
    "labels,kept",
    [
        ({"container": "app", "pod": "app-1"}, True),
        ({"container": "", "pod": "app-1"}, False),
        ({"container": "", "pod": "app-1", "image": "pause"}, False),
        ({"container": "", "pod": ""}, True),
    ],
    ids=["container", "pod-total", "pause-container", "whole-host"],
)
def test_a_plain_sum_over_a_pod_counts_each_container_once(labels, kept):
    """A pod's total and its pause container repeat what its containers report."""
    series = {"__name__": "container_memory_working_set_bytes", **labels}
    assert _kept("kubernetes-cadvisor", series) is kept


def test_a_pods_network_counters_are_kept_although_they_name_no_container():
    series = {"container": "", "pod": "app-1"}
    for name in (
        "container_network_receive_bytes_total",
        "container_network_transmit_bytes_total",
    ):
        assert _kept("kubernetes-cadvisor", {"__name__": name, **series})


@pytest.mark.parametrize(
    "name",
    [
        "apiserver_request_total",
        "etcd_request_duration_seconds_bucket",
        "kubelet_volume_stats_capacity_bytes",
        "process_start_time_seconds",
    ],
)
def test_the_kubelet_job_keeps_the_server_nodes_whole_registry(name):
    """No other job scrapes the process, so a family dropped here is stored nowhere."""
    assert _kept("kubernetes-kubelet", {"__name__": name})
