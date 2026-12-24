"""Karma colours and ranks every `severity` value an alert rule carries.

A severity missing from `karma_severities` renders as a grey chip and sorts after every
ranked group, so a new critical-like value would read as the least urgent alert on screen.

Karma's history graph reaches Prometheus: the config rewrites the pod-name address Prometheus
stamps on an alert, and Prometheus's fence admits Karma.
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from _k8s_render import render_role_template

RULE_DIRS = [
    K8S_ROLES / "observability" / "files" / "rules",
    K8S_ROLES / "loki-homelab" / "files" / "rules",
]


def _rule_severities() -> set[str]:
    found = set()
    for rule_dir in RULE_DIRS:
        for path in sorted(rule_dir.glob("*.yaml")):
            rule_file: dict = as_object(
                yaml_fast.safe_load(path.read_text()) or {}, path.name
            )
            for group in rule_file.get("groups", []):
                for rule in group.get("rules", []):
                    severity = rule.get("labels", {}).get("severity")
                    if severity:
                        found.add(severity)
    return found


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


def uncovered(severities: set[str], config: dict) -> list[str]:
    """Severities with no colour or no sort rank in a Karma config."""
    colours = {c["value"] for c in config["labels"]["color"]["custom"]["severity"]}
    ranks = set(config["grid"]["sorting"]["customValues"]["labels"]["severity"])
    return sorted(s for s in severities if s not in colours or s not in ranks)


def test_every_rule_severity_has_a_colour_and_a_rank():
    # fact: k8s/roles/karma/CLAUDE.md#Notable
    severities = _rule_severities()
    assert {"critical", "warning", "info"} <= severities, severities
    config = _karma_config()
    assert config["grid"]["sorting"]["label"] == "severity", config["grid"]
    assert uncovered(severities, config) == [], (
        "add each to karma_severities in k8s/roles/karma/defaults/main.yml"
    )


def test_a_severity_missing_from_the_config_is_flagged():
    config = _karma_config()
    config["labels"]["color"]["custom"]["severity"] = [
        c
        for c in config["labels"]["color"]["custom"]["severity"]
        if c["value"] != "info"
    ]
    assert uncovered({"critical", "info"}, config) == ["info"]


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
