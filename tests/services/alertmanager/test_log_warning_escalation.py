"""A log warning that holds for 48 hours pages as a critical, once.

loki-homelab's ruler writes no `ALERTS` series. The Prometheus `WarningUnresolved` rule reads the
log warnings it names from `homelab_log_alert`; its promtool test holds the 48 hours. A warning
with a `for:` cannot go that way, so `homelab-logs.yaml` carries a `WarningUnresolved` copy for
`CrowdsecRefreshFailing`. This module holds the copy to its warning's expression at earlier
offsets, holds the named warnings to what that arm can raise, and walks the rendered Alertmanager
config for where the copy posts and what it holds back.

Run: uv run pytest tests/services/alertmanager/test_log_warning_escalation.py
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _helpers import K8S_ROLES
from test_alertmanager_inhibits import inhibited
from test_alertmanager_routing import reached, route_tree

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
META_RULES = K8S_ROLES / "observability" / "files" / "rules" / "alerting-meta.yaml"
ESCALATION = "WarningUnresolved"
COPIED = {"CrowdsecRefreshFailing"}
NAMED = {
    "LokiSecurityLogSilent",
    "TftAssistantCrawlFailing",
    "KarakeepTaggingFailing",
    "ConfigarrSyncLoggedError",
    "CloudflareDdnsUpdateFailing",
    "CloudflareDdnsUpdateSilent",
    "MaintainerrErrorsFound",
}
RANGE = re.compile(r"\[(\d+)([mh])\]")


def _rules() -> list[dict]:
    doc: dict = as_object(yaml_fast.safe_load(LOG_RULES.read_text()), "rules")
    [group] = doc["groups"]
    return group["rules"]


COPIES = {
    r["labels"]["escalated_from"]: r for r in _rules() if r["alert"] == ESCALATION
}


def _flat(expr: str) -> str:
    return " ".join(expr.split())


def _held_48h(expr: str) -> str:
    """`expr` as it must be true now and at earlier offsets to have held for 48 hours."""
    # A rollout renames pods, so a copy sums over them and survives it.
    arm = _flat(expr).replace("sum by (pod) (", "sum(", 1)
    legs = [arm] + [RANGE.sub(rf"[\1\2] offset {h}h", arm) for h in (12, 24, 36, 48)]
    return " and on() ".join(legs)


def test_the_copied_warnings_are_the_ones_named_here():
    assert set(COPIES) == COPIED


@pytest.mark.parametrize("source", sorted(COPIED))
def test_a_copy_reads_its_warnings_expression_across_48_hours(source):
    [warning] = [r for r in _rules() if r["alert"] == source]
    copy = COPIES[source]
    assert _flat(copy["expr"]) == _held_48h(warning["expr"])
    assert warning["labels"]["severity"] == "warning"
    assert copy["labels"]["severity"] == "critical"
    assert copy["labels"]["service"] == warning["labels"]["service"]
    assert copy["labels"]["escalated_service"] == warning["labels"]["service"]


def test_the_general_rule_names_the_warnings_that_hold_no_for():
    doc: dict = as_object(yaml_fast.safe_load(META_RULES.read_text()), "rules")
    [rule] = [
        r
        for group in doc["groups"]
        for r in group["rules"]
        if r.get("alert") == ESCALATION
    ]
    named = set(re.findall(r'homelab_log_alert\{alertname=~"([^"]+)"\}', rule["expr"]))
    assert [set(one.split("|")) for one in named] == [NAMED]
    warnings = {r["alert"]: r for r in _rules() if r["alert"] in NAMED}
    assert set(warnings) == NAMED
    for name, warning in warnings.items():
        assert warning["labels"]["severity"] == "warning", name
        assert "for" not in warning, f"{name}: a Loki restart would start its age again"


def _fired(source: str) -> dict[str, str]:
    """The labels the log warning `source` fires with."""
    [warning] = [r for r in _rules() if r["alert"] == source]
    return {"alertname": source, **warning["labels"]}


@pytest.mark.parametrize("source", sorted(COPIED))
def test_a_copy_rings_and_holds_its_own_warning_only(source):
    copy = {"alertname": ESCALATION, **COPIES[source]["labels"]}
    assert [r["receiver"] for r in reached(route_tree(), copy)] == ["critical"]
    assert inhibited(_fired(source), [copy])
    assert [o for o in sorted(NAMED) if inhibited(_fired(o), [copy])] == []
