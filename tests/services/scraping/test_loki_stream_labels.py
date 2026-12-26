"""loki-homelab's `job` label values have one owner: `loki_streams` in estate/vars.yml.

Both shippers, the cluster's Alloy and the Pi's rsyslog forwarder, stamp their streams from it,
and monitor-bridge's settings render its selectors from it. Neither direction is checked by the render alone, so this holds both:

- every `job` value the owner lists is one a shipper emits, and every value a shipper emits is
  listed. A dead entry such as the `job="traefik"` monitor-bridge once selected on is
  the first half's failure.
- every `job` value a consumer selects on is one the owner lists. A selector on a value nothing
  emits matches no stream, and a freshness or error arm reads that silence as health.

Consumers that cannot render an Ansible var are read where they live: the Grafana dashboards'
queries against loki-homelab, the deploy-annotation expr, every module-level `*_LOGQL`
constant in probe.py, and every rule in loki-homelab's `files/rules/`. The
observability Loki is a separate store (decision KL1) with its own labels, so dashboard queries
against it are out of scope.

The rule files get four more checks, because a `job` check passes a `container`, `machine` or
`app` matcher unread, and a rule on a selector that matches nothing never fires: each label name
is one the shipped streams carry, each `machine` value is one `loki_streams` lists, each
`container` value is a container a rendered template declares, and each silence rule stays on
its side of the Pi boundary.
"""

import ast
import json
import re

import pytest

from lib.estate import host_vars, shared_vars
from lib.json_types import as_object
from _helpers import load_yaml
from _k8s_render import render_pod_env, render_role_template
from _loki_streams import (
    LOKI_STREAM_LABELS,
    _PI_STREAMS,
    _selector_labels,
    _selector_matches,
)
from lib import yaml_fast
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

OWNER = shared_vars()["loki_streams"]
OWNER_JOBS = {labels["job"] for labels in OWNER.values()}


_OBSERVABILITY = REPO / "k8s/roles/observability"
_LOKI_RULES = REPO / "k8s/roles/loki-homelab/files/rules"
_LOGQL_MODULE_ROOT = REPO / "scripts/diagnostics/probe_lib"


def _emitted_jobs(config: str) -> set[str]:
    """The `job` values a rendered config stamps.

    Alloy writes them in file targets and relabel rules, and the Pi's forwarder in a JSON object.
    """
    found = set(re.findall(r'"job"\s*[=:]\s*"([^"]+)"', config))
    found |= set(
        re.findall(
            r'target_label\s*=\s*"job"\s*\n\s*replacement\s*=\s*"([^"]+)"', config
        )
    )
    return found


def _selected_jobs(expr: str) -> set[str]:
    """The `job` values a LogQL expression selects on with `=` or `=~`.

    A regex alternation is split into its members. A Grafana template variable (`$app`) is
    skipped, since its value is chosen at view time. A negative matcher selects nothing.
    """
    jobs = set()
    for op, value in re.findall(r'\bjob\s*(=~|=)\s*"([^"]*)"', expr):
        members = value.split("|") if op == "=~" else [value]
        jobs |= {m for m in members if m and "$" not in m}
    return jobs


def _pi_forwarder_config() -> str:
    """The config the Pi installs, from the rendered package, not the template."""
    package = host_mode.render_host("daniel-pi")
    return package.files["/usr/lib/homelab/homelab-log-forwarder.conf"][0].decode()


def _shipper_configs() -> dict[str, str]:
    return {
        "loki-homelab": render_role_template("loki-homelab", "config/config.alloy.j2"),
        "daniel-pi": _pi_forwarder_config(),
    }


def _monitor_bridge_selectors() -> dict[str, str]:
    return {
        "env " + key: str(value)
        for key, value in render_pod_env("monitor-bridge").items()
        if str(value).startswith("{") and "}" in str(value)
    }


def _logql_constants() -> dict[str, str]:
    """Every module-level `*_LOGQL` string constant under the probe root."""
    found = {}
    for path in sorted(_LOGQL_MODULE_ROOT.rglob("*.py")):
        for node in ast.parse(path.read_text()).body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.endswith("_LOGQL")
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                found[f"{path.name} {node.targets[0].id}"] = node.value.value
    return found


def _dashboard_queries() -> dict[str, str]:
    """Each dashboard query whose datasource is loki-homelab, keyed by board and position."""
    defaults: dict = as_object(
        load_yaml(_OBSERVABILITY / "defaults/main.yml"), "defaults/main.yml"
    )
    uid = defaults["observability_loki_homelab_uid"]
    found = {}

    def walk(node, datasource, where):
        if isinstance(node, dict):
            datasource = node.get("datasource", datasource)
            for key, value in node.items():
                if key in ("expr", "query") and isinstance(value, str):
                    if isinstance(datasource, dict) and datasource.get("uid") == uid:
                        found[f"{where} #{len(found)}"] = value
                else:
                    walk(value, datasource, where)
        elif isinstance(node, list):
            for item in node:
                walk(item, datasource, where)

    for path in sorted((_OBSERVABILITY / "files/dashboards").rglob("*.json")):
        walk(json.loads(path.read_text()), None, path.name)
    return found


def _loki_rule_exprs() -> dict[str, str]:
    """Each rule's `expr` in loki-homelab's rule files, keyed `<file> <rule name>`."""
    found = {}
    for path in sorted(_LOKI_RULES.glob("*.yaml")):
        rules: dict = as_object(load_yaml(path), path.name)
        for group in rules["groups"]:
            for rule in group["rules"]:
                name = rule.get("alert") or rule.get("record")
                found[f"{path.name} {name}"] = rule["expr"]
    return found


def _consumers() -> dict[str, str]:
    defaults: dict = as_object(
        load_yaml(_OBSERVABILITY / "defaults/main.yml"), "defaults/main.yml"
    )
    annotations = (
        "observability_deploy_annotation_expr",
        "observability_flux_deploy_annotation_expr",
    )
    return {
        **_monitor_bridge_selectors(),
        **_logql_constants(),
        **_dashboard_queries(),
        **_loki_rule_exprs(),
        **{name: defaults[name] for name in annotations},
    }


def _unknown_jobs(consumers: dict[str, str]) -> dict[str, list[str]]:
    return {
        name: sorted(_selected_jobs(expr) - OWNER_JOBS)
        for name, expr in consumers.items()
        if _selected_jobs(expr) - OWNER_JOBS
    }


def test_the_owner_lists_every_stream_role():
    assert set(OWNER) >= {
        "cluster_pods",
        "host_syslog",
        "host_authlog",
        "k8s_audit",
        "pi_health",
    }


@pytest.mark.parametrize("name", ["loki-homelab", "daniel-pi"])
def test_each_shipper_emits_only_owner_values(name):
    emitted = _emitted_jobs(_shipper_configs()[name])
    assert emitted, f"{name}: no `job` value parsed, so the config shape changed"
    assert emitted <= OWNER_JOBS, (
        f"{name} stamps job values loki_streams does not list: {sorted(emitted - OWNER_JOBS)}"
    )


def _unemitted(owner_jobs: set[str], configs: dict[str, str]) -> set[str]:
    emitted = set().union(*(_emitted_jobs(text) for text in configs.values()))
    return owner_jobs - emitted


def test_every_owner_value_is_emitted():
    dead = _unemitted(OWNER_JOBS, _shipper_configs())
    assert not dead, (
        "loki_streams lists job values no shipper emits, so a selector on them matches "
        f"nothing: {sorted(dead)}"
    )


def test_an_owner_value_nothing_emits_is_flagged():
    assert _unemitted(OWNER_JOBS | {"traefik"}, _shipper_configs()) == {"traefik"}


def test_the_consumer_census_finds_its_named_members():
    consumers = _consumers()
    for name in (
        "monitor_checks.py STREAK_LOGQL",
        "observability_deploy_annotation_expr",
        "observability_flux_deploy_annotation_expr",
        "homelab-logs.yaml LokiPodLogsSilent",
        "homelab-logs.yaml WorkloadLogErrors",
        "homelab-logs.yaml HostLogErrors",
        "homelab-logs.yaml HostOutOfMemoryKill",
        "homelab-logs.yaml HostFilesystemRemountedReadOnly",
        "homelab-logs.yaml CloudflareDdnsDirectUpdateSilent",
        "homelab-logs.yaml CloudflareDdnsProxiedUpdateSilent",
        "homelab-logs.yaml TftAssistantCrawlFailing",
    ):
        assert name in consumers, f"{name} is no longer found, so it is unchecked"
    boards = {name.split(" #")[0] for name in _dashboard_queries()}
    assert "landings.json" in boards, sorted(boards)


def test_every_consumer_selects_only_owner_values():
    unknown = _unknown_jobs(_consumers())
    assert not unknown, (
        "these consumers select job values no shipper emits, so the query matches no "
        f"stream and reads as silence: {unknown}"
    )


def test_a_consumer_on_a_dead_job_is_flagged():
    assert _unknown_jobs({"dead": '{job=~"authlog|syslog|traefik"}'}) == {
        "dead": ["traefik"]
    }


def test_a_consumer_on_owner_values_is_clean():
    assert not _unknown_jobs(
        {"ok": '{job=~"authlog|syslog", machine!="daniel-pi"}', "var": '{job="$app"}'}
    )


def test_a_config_emitting_an_unlisted_job_is_flagged():
    config = 'rule {\n    target_label = "job"\n    replacement  = "docker"\n  }'
    assert _emitted_jobs(config) - OWNER_JOBS == {"docker"}


# A selector reaches the rule-file checks through `_stream_selectors`.


def _stream_selectors(expr: str) -> list[str]:
    """Each `{...}` stream selector in a LogQL expression."""
    return re.findall(r"\{[^{}]*\}", expr)


def _label_values(expr: str, label: str) -> set[str]:
    """The values an expression's selectors name for `label`, with any matcher.

    A regex alternation is split into its members, so `=~"a|b"` names `a` and `b`, and a
    pattern such as `.+` stays one value no owner lists.
    """
    values = set()
    for selector in _stream_selectors(expr):
        for name, op, value in re.findall(
            r'(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"', selector
        ):
            if name == label:
                values |= set(value.split("|")) if "~" in op else {value}
    return values


def _unknown_labels(exprs: dict[str, str]) -> dict[str, list[str]]:
    found = {}
    for name, expr in exprs.items():
        labels = set().union(*(_selector_labels(s) for s in _stream_selectors(expr)))
        if labels - LOKI_STREAM_LABELS:
            found[name] = sorted(labels - LOKI_STREAM_LABELS)
    return found


def test_loki_rules_select_on_stream_labels_is_clean():
    exprs = _loki_rule_exprs()
    named = set().union(
        *(_selector_labels(s) for e in exprs.values() for s in _stream_selectors(e))
    )
    assert {"job", "machine", "container"} <= named, (
        f"the rule selectors name only {sorted(named)}, so this check reads too little"
    )
    assert not _unknown_labels(exprs), (
        "a Loki rule selects on a label no shipped stream carries, so it matches no "
        "stream and its count reads zero forever"
    )


def test_a_loki_rule_on_an_app_label_is_flagged():
    assert _unknown_labels({"r": 'count_over_time({app="uptime-kuma"}[3h])'}) == {
        "r": ["app"]
    }


def _unknown_grouping(exprs: dict[str, str]) -> dict[str, list[str]]:
    """Each rule's `by (...)` labels that no stream carries and its own `regexp` does not capture.

    A `sum by` on an absent label still fires, with that label empty, so the alert names no
    program or container and nothing else reads as wrong.
    """
    found = {}
    for name, expr in exprs.items():
        grouped = {
            label.strip()
            for clause in re.findall(r"\bby\s*\(([^)]*)\)", expr)
            for label in clause.split(",")
            if label.strip()
        }
        known = LOKI_STREAM_LABELS | set(re.findall(r"\(\?P<(\w+)>", expr))
        if grouped - known:
            found[name] = sorted(grouped - known)
    return found


def test_loki_rules_group_by_stream_labels_is_clean():
    exprs = _loki_rule_exprs()
    assert "by (machine, program)" in exprs["homelab-logs.yaml HostLogErrors"], (
        "HostLogErrors no longer groups by program, so this check no longer reads it"
    )
    assert not _unknown_grouping(exprs), (
        "a Loki rule groups by a label no shipped stream carries, so its alert fires "
        "with that label empty"
    )


def test_a_loki_rule_grouping_by_an_absent_label_is_flagged():
    expr = 'sum by (machine, tag) (count_over_time({job="syslog"}[1h])) > 3'
    assert _unknown_grouping({"r": expr}) == {"r": ["tag"]}


def test_a_loki_rule_may_group_by_a_label_it_captures_and_no_other():
    counted = 'count_over_time({job="k8s"} | regexp `(?P<volume>pvc-.+)` [1h])'
    assert _unknown_grouping({"r": f"sum by (volume) ({counted})"}) == {}
    assert _unknown_grouping({"r": f"sum by (volume, tag) ({counted})"}) == {
        "r": ["tag"]
    }


def _cluster_hosts() -> set[str]:
    observability: dict = as_object(
        load_yaml(_OBSERVABILITY / "defaults/main.yml"), "defaults/main.yml"
    )
    # Alloy is a DaemonSet, so a node whose taint keeps DaemonSets off ships no host log.
    return {
        host
        for host in observability["observability_expected_hosts"]
        if host != "daniel-pi" and "k3s_agent_node_taints" not in host_vars(host)
    }


def _unknown_machines(exprs: dict[str, str]) -> dict[str, list[str]]:
    # Alloy stamps a cluster host's own name, so loki_streams lists no machine for its streams.
    known = _cluster_hosts() | {
        labels["machine"] for labels in OWNER.values() if "machine" in labels
    }
    return {
        name: sorted(_label_values(expr, "machine") - known)
        for name, expr in exprs.items()
        if _label_values(expr, "machine") - known
    }


def test_loki_rules_name_owner_machines_is_clean():
    exprs = _loki_rule_exprs()
    named = set().union(*(_label_values(e, "machine") for e in exprs.values()))
    assert "daniel-pi" in named, "no rule names a machine, so this check reads nothing"
    assert not _unknown_machines(exprs), (
        "a Loki rule names a machine no shipped stream carries; a `!=` on it excludes "
        "nothing and an `=` on it matches nothing"
    )


def test_a_loki_rule_on_an_unknown_machine_is_flagged():
    expr = 'absent_over_time({job="syslog", machine!="daniel-laptop"}[3h])'
    assert _unknown_machines({"r": expr}) == {"r": ["daniel-laptop"]}


# A value with no entry fails, so a new rule adds its mapping.
_RULE_CONTAINERS = {
    # The rules tell the two cloudflare-ddns Deployments apart by `pod`.
    "cloudflare-ddns": ("cloudflare-ddns", "deployment-direct.yaml"),
    "home-assistant": ("home-assistant", "deployment.yaml"),
    "soularr": ("slskd", "deployment.yaml"),
    "configarr": ("configarr", "cronjob.yaml"),
    "tft-assistant-crawler": ("tft-assistant", "deployment.yaml"),
    "karakeep": ("karakeep", "deployment.yaml"),
    "loki": ("loki-homelab", "deployment.yaml"),
    "access-log-rotate": ("traefik", "deployment.yaml"),
    "crowdsec": ("crowdsec", "deployment.yaml"),
    "crowdsec-agent": ("traefik", "deployment.yaml"),
}


def _declared_containers(role: str, template: str) -> set[str]:
    names = set()
    for doc in yaml_fast.safe_load_all(render_role_template(role, template)):
        manifest: dict = as_object(doc or {}, f"{role} {template}")
        spec = manifest.get("spec") or {}
        spec = spec.get("jobTemplate", {}).get("spec") or spec
        pod = spec.get("template", {}).get("spec") or {}
        names |= {c["name"] for c in pod.get("containers", [])}
    return names


def _undeclared_containers(
    exprs: dict[str, str], mapping: dict[str, tuple[str, str]] = _RULE_CONTAINERS
) -> dict[str, list[str]]:
    found = {}
    for name, expr in exprs.items():
        for value in sorted(_label_values(expr, "container")):
            if value not in mapping:
                found.setdefault(name, []).append(f"{value}: no template is mapped")
            elif value not in _declared_containers(*mapping[value]):
                role, template = mapping[value]
                found.setdefault(name, []).append(
                    f"{value}: {role}/{template} declares none"
                )
    return found


def test_loki_rules_select_declared_containers_is_clean():
    exprs = _loki_rule_exprs()
    named = set().union(*(_label_values(e, "container") for e in exprs.values()))
    assert "cloudflare-ddns" in named, (
        "no rule names a container, so this check reads nothing"
    )
    assert not _undeclared_containers(exprs)


def test_workload_log_errors_gives_soularr_its_own_threshold():
    expr = _loki_rule_exprs()["homelab-logs.yaml WorkloadLogErrors"]
    generic, _, soularr = expr.split(" or ")
    assert 'container!~"soularr|loki|access-log-rotate"' in generic
    assert generic.rstrip().endswith("> 20")
    assert 'container="soularr"' in soularr and soularr.rstrip().endswith("> 60")


def test_workload_log_errors_skips_the_queries_loki_and_the_access_log_hold():
    expr = _loki_rule_exprs()["homelab-logs.yaml WorkloadLogErrors"]
    _, queried, _ = expr.split(" or ")
    assert 'container=~"loki|access-log-rotate"' in queried and "!= `query=`" in queried
    assert queried.rstrip().endswith("> 20")


def test_a_loki_rule_on_an_undeclared_container_is_flagged():
    expr = 'count_over_time({container="uptime-kuma2"} |= "x" [3h])'
    assert _undeclared_containers({"r": expr}) == {
        "r": ["uptime-kuma2: no template is mapped"]
    }
    mapping = {"uptime-kuma2": ("cloudflare-ddns", "deployment-direct.yaml")}
    assert _undeclared_containers({"r": expr}, mapping) == {
        "r": ["uptime-kuma2: cloudflare-ddns/deployment-direct.yaml declares none"]
    }


# A cluster rule that also matched a Pi stream would stay above zero through a total cluster outage
# and never fire.
_SILENCE_RULES = {
    "homelab-logs.yaml LokiHostLogsSilent": {"host_syslog", "host_authlog"},
    "homelab-logs.yaml LokiSecurityLogSilent": {"k8s_audit", "host_authlog"},
    "homelab-logs.yaml LokiPodLogsSilent": {"cluster_pods"},
    "homelab-logs.yaml LokiPiLogsSilent": {"pi_health"},
    # One per cloudflare-ddns Deployment, each on the cluster pod stream.
    "homelab-logs.yaml CloudflareDdnsDirectUpdateSilent": {"cluster_pods"},
    "homelab-logs.yaml CloudflareDdnsProxiedUpdateSilent": {"cluster_pods"},
}

# The `cluster_pods` stub is an authelia stream with no `pod`, so these rules would read as missing
# their stream.
_SILENCE_STREAM_EXTRA = {
    "homelab-logs.yaml CloudflareDdnsDirectUpdateSilent": {
        "container": "cloudflare-ddns",
        "pod": "cloudflare-ddns-direct-5c9d7b6f4-x7k2q",
    },
    "homelab-logs.yaml CloudflareDdnsProxiedUpdateSilent": {
        "container": "cloudflare-ddns",
        "pod": "cloudflare-ddns-proxied-6d8c5f7b9-m4n8p",
    },
}


def _stream_labels(role: str) -> dict[str, str]:
    """A stream's labels: the owner's, plus the `machine` and `container` a live stream adds."""
    if role in _PI_STREAMS:
        return _PI_STREAMS[role]
    return {**OWNER[role], "machine": "daniel-box", "container": "authelia"}


def _pi_boundary_problems(
    exprs: dict[str, str], rules: dict[str, set[str]] = _SILENCE_RULES
) -> list[str]:
    problems = []
    for name, own in rules.items():
        selectors = _stream_selectors(exprs.get(name, ""))
        if not selectors:
            problems.append(f"{name}: no stream selector")
            continue
        on_pi = own <= set(_PI_STREAMS)
        for role in OWNER:
            labels = _stream_labels(role)
            if role == "cluster_pods":
                labels = {**labels, **_SILENCE_STREAM_EXTRA.get(name, {})}
            matches = any(_selector_matches(s, labels) for s in selectors)
            if role in own and not matches:
                problems.append(f"{name}: misses its own {role} stream")
            elif matches and (role in _PI_STREAMS) != on_pi:
                problems.append(f"{name}: also matches {role}, across the Pi boundary")
    return problems


def test_the_silence_rules_are_the_absent_rules():
    absent = {n for n, e in _loki_rule_exprs().items() if "absent_over_time" in e}
    assert absent == set(_SILENCE_RULES), (
        "every silence rule needs its streams in _SILENCE_RULES, or the Pi boundary goes "
        f"unchecked for it: {sorted(absent ^ set(_SILENCE_RULES))}"
    )


def test_the_silence_rules_hold_the_pi_boundary_is_clean():
    assert not _pi_boundary_problems(_loki_rule_exprs())


def test_a_cluster_silence_rule_that_counts_a_pi_stream_is_flagged():
    # A host selector that matches the Pi's streams too.
    expr = 'absent_over_time({job=~"authlog|syslog"}[3h])'
    rules = {"r": {"host_syslog", "host_authlog"}}
    assert _pi_boundary_problems({"r": expr}, rules) == [
        "r: also matches pi_health, across the Pi boundary"
    ]


def _hosts_without_their_own_arm(expr: str, hosts: set[str]) -> set[str]:
    """The hosts whose silence no selector of `expr` shows on its own.

    A selector that also matches another host's stream stays non-empty while that host ships.
    """
    streams = {
        host: {**OWNER[role], "machine": host}
        for role in ("host_syslog", "host_authlog")
        for host in hosts
    }
    alone = set()
    for selector in _stream_selectors(expr):
        matched = {h for h, s in streams.items() if _selector_matches(selector, s)}
        if len(matched) == 1:
            alone |= matched
    return hosts - alone


@pytest.mark.parametrize("rule", ["LokiHostLogsSilent", "LokiSecurityLogSilent"])
def test_a_host_silence_rule_judges_each_host_alone_is_clean(rule):
    hosts = _cluster_hosts()
    assert {"daniel-box", "daniel-server"} <= hosts
    expr = _loki_rule_exprs()[f"homelab-logs.yaml {rule}"]
    assert not _hosts_without_their_own_arm(expr, hosts)


def test_the_security_log_rule_judges_each_log_alone():
    """One selector over both logs stays non-empty while either still ships."""
    expr = _loki_rule_exprs()["homelab-logs.yaml LokiSecurityLogSilent"]
    for selector in _stream_selectors(expr):
        jobs = {
            role
            for role in ("k8s_audit", "host_authlog", "host_syslog")
            for host in _cluster_hosts()
            if _selector_matches(selector, {**OWNER[role], "machine": host})
        }
        assert len(jobs) == 1, selector


def test_one_selector_over_both_hosts_is_flagged():
    expr = 'absent_over_time({job=~"authlog|syslog", machine!="daniel-pi"}[3h])'
    hosts = _cluster_hosts()
    assert _hosts_without_their_own_arm(expr, hosts) == hosts


def test_host_oom_rule_has_an_arm_for_the_pi_journal_file():
    expr = _loki_rule_exprs()["homelab-logs.yaml HostOutOfMemoryKill"]
    pi_journal = {
        **_PI_STREAMS["pi_health"],
        "filename": "/var/log/pi-health/journal.log",
    }
    assert any(_selector_matches(s, pi_journal) for s in _stream_selectors(expr))
