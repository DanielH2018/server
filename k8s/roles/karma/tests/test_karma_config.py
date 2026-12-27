"""Karma's history graph reaches Prometheus.

The config rewrites the pod-name address Prometheus stamps on an alert, and Prometheus's fence
admits Karma.
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import render_role_template


def _karma_config() -> dict:
    configmaps: list[dict] = [
        as_object(d, "karma configmap.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("karma", "configmap.yaml")
        )
        if d
    ]
    (configmap,) = configmaps
    return as_object(yaml_fast.safe_load(configmap["data"]["karma.yaml"]), "karma.yaml")


def _history_uri(source: str) -> str | None:
    """The address Karma queries for `source`, or None when no rule rewrites it."""
    for rule in _karma_config()["history"]["rewrite"]:
        # Karma anchors each pattern at both ends.
        if re.fullmatch(rule["source"], source):
            return rule["uri"]
    return None


@pytest.mark.parametrize(
    "pod", ["prometheus-6fdf7589b7-dj2rn", "prometheus-dcbd66c88-dsvhf"]
)
def test_history_queries_the_prometheus_service_for_any_pod_name(pod):
    # fact: k8s/roles/karma/CLAUDE.md#Notable
    assert (
        _history_uri(f"http://{pod}:9090")
        == "http://prometheus.observability.svc.cluster.local:9090"
    )


def test_history_leaves_a_loki_link_alone():
    """Prometheus holds no Loki alert, and an empty address draws a "never fired" graph."""
    assert _history_uri("/explore?left=%7B%22queries%22%3A%5B%5D%7D") is None


def test_prometheus_admits_karma():
    policy: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("netpol-baseline", "networkpolicy-prometheus.yaml")
        ),
        "networkpolicy-prometheus.yaml",
    )
    admitted = {
        (peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], app)
        for rule in policy["spec"]["ingress"]
        if {"protocol": "TCP", "port": 9090} in rule["ports"]
        for peer in rule["from"]
        if "namespaceSelector" in peer
        for expression in peer["podSelector"].get("matchExpressions", [])
        for app in expression["values"]
    }
    assert ("homelab", "karma") in admitted, admitted
