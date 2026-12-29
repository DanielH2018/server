"""A log warning that holds for 48 hours pages as a critical, once.

The Prometheus `WarningUnresolved` rule reads `ALERTS`, which loki-homelab's ruler never writes,
so `homelab-logs.yaml` carries a `WarningUnresolved` copy for the log warnings that need a person
and can last for days. This module holds each copy to its warning's expression at earlier offsets, and walks the
rendered Alertmanager config for where the copy posts and what it holds back.

Run: uv run pytest tests/services/alertmanager/test_log_warning_escalation.py
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _helpers import K8S_ROLES
from test_alertmanager_host_check_inhibit import inhibited
from test_alertmanager_routing import reached, route_tree

LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
ESCALATION = "WarningUnresolved"
COPIED = {
    "LokiSecurityLogSilent",
    "TftAssistantCrawlFailing",
    "KarakeepTaggingFailing",
    "CrowdsecRefreshFailing",
    "ConfigarrSyncLoggedError",
    "CloudflareDdnsUpdateFailing",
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
    arms = _flat(expr).split(" or ")
    # A window of a day or more overlaps itself at 24h steps, so it takes fewer of them.
    hours = [int(n) for n, unit in RANGE.findall(expr) if unit == "h"]
    offsets = (24, 48) if max(hours, default=0) >= 24 else (12, 24, 36, 48)
    held = []
    for arm in arms:
        # A rollout renames pods, so a copy sums over them and survives it.
        if arm.startswith("sum by (pod) ("):
            arm = "sum(" + arm.removeprefix("sum by (pod) (")
        legs = [arm] + [RANGE.sub(rf"[\1\2] offset {h}h", arm) for h in offsets]
        joiner = " and " if arm.startswith("absent_over_time(") else " and on() "
        held.append(joiner.join(legs))
    if len(held) == 1:
        return held[0]
    return " or ".join(f"( {one} )" for one in held)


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


def _fired(source: str, **series: str) -> tuple[dict[str, str], dict[str, str]]:
    """The labels `source` and its copy fire with for `series`."""
    [warning] = [r for r in _rules() if r["alert"] == source]
    return (
        {"alertname": source, **warning["labels"], **series},
        {"alertname": ESCALATION, **COPIES[source]["labels"], **series},
    )


@pytest.mark.parametrize("source", sorted(COPIED))
def test_a_copy_rings_and_holds_its_own_warning_only(source):
    warning, copy = _fired(source)
    assert [r["receiver"] for r in reached(route_tree(), copy)] == ["discord", "email"]
    assert inhibited(warning, [copy])
    others = [_fired(other)[0] for other in COPIED - {source}]
    assert [o["alertname"] for o in others if inhibited(o, [copy])] == []


def test_a_silent_log_copy_holds_the_warning_of_its_own_log_only():
    box = {"job": "authlog", "machine": "daniel-box"}
    warning, copy = _fired("LokiSecurityLogSilent", **box)
    elsewhere, _ = _fired("LokiSecurityLogSilent", **box | {"machine": "daniel-server"})
    assert inhibited(warning, [copy])
    assert not inhibited(elsewhere, [copy])
