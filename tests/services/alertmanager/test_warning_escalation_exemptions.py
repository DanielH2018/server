"""#8218: a warning that fires for 48 hours escalates to a critical, unless it holds by design.

`WarningUnresolved` (`alerting-meta.yaml`) selects firing warnings from `ALERTS`, the series
Prometheus writes for every rule's alerts with the rule's labels. Its promtool test feeds
`ALERTS` directly, so this module holds the real rules' labels to that selector: every paging
warning escalates except the rules that carry `escalate: "false"`. It also walks the rendered
Alertmanager config, so an escalation pages Discord and email, and the HostCheckOverdue
duplicate stays inhibited after it escalates.

Run: uv run pytest tests/services/alertmanager/test_warning_escalation_exemptions.py
"""

import re
from functools import cache

from lib import yaml_fast
from lib.json_types import as_object
from _helpers import K8S_ROLES
from test_alertmanager_host_check_inhibit import (
    MATCHER,
    _matcher,
    inhibited,
)
from test_alertmanager_routing import (
    inherited,
    reached,
    rendered_alertmanager,
    route_tree,
)

RULES = K8S_ROLES / "observability" / "files" / "rules"
ESCALATION = "WarningUnresolved"
HOLDS_BY_DESIGN = {
    "DeployHoldActive",
    "FluxSuspended",
    "HomeAssistantRepairsOpen",
    "PrometheusLookbackShort",
    "AideCheckFailed",
    "RkhunterScanFailed",
    "ClaudeTriageNotDiagnosing",
    "RenovateAgentLandsNothing",
    "ClaudeDotfilesTagOld",
    "K8sJobCreationRateHigh",
}
SELECTOR = re.compile(r"ALERTS\{([^}]*)\}")


@cache
def alert_rules() -> tuple[dict, ...]:
    found: list[dict] = []
    for path in sorted(RULES.glob("*.yaml")):
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        found.extend(
            rule
            for group in doc["groups"]
            for rule in group["rules"]
            if "alert" in rule
        )
    return tuple(found)


def escalation_rule() -> dict:
    [rule] = [r for r in alert_rules() if r["alert"] == ESCALATION]
    return rule


def escalates(rule: dict) -> bool:
    """Whether the ALERTS series of `rule`, firing, matches the escalation's selector."""
    selectors = {
        s
        for s in SELECTOR.findall(escalation_rule()["expr"])
        if 'alertname="Watchdog"' not in s
    }
    [selector] = selectors
    series = {"alertname": rule["alert"], "alertstate": "firing", **rule["labels"]}
    return all(_matcher(m.strip(), series) for m in selector.split(","))


def escalated(source: dict[str, str]) -> dict[str, str]:
    """The labels WarningUnresolved fires with for the warning `source`."""
    return {
        **source,
        **escalation_rule()["labels"],
        "alertname": ESCALATION,
        "escalated_from": source["alertname"],
        "escalated_service": source["service"],
    }


def test_only_the_paging_warnings_escalate_and_not_those_that_hold_by_design():
    warnings, others = [], []
    for r in alert_rules():
        pages = r["labels"]["severity"] == "warning" and "shadow" not in r["labels"]
        (warnings if pages else others).append(r)
    assert {"CheckFailed", "CheckNotReporting", "HostCheckOverdue"} <= {
        r["alert"] for r in warnings if escalates(r)
    }
    assert {r["alert"] for r in warnings if not escalates(r)} == HOLDS_BY_DESIGN
    assert [r["alert"] for r in others if escalates(r)] == []


def test_an_escalation_pages_discord_and_email():
    target = escalated(
        {
            "alertname": "CheckFailed",
            "severity": "warning",
            "service": "daniel-box",
        }
    )
    assert [r["receiver"] for r in reached(route_tree(), target)] == [
        "discord",
        "email",
    ]


def test_an_escalation_groups_by_the_warning_and_the_check_it_escalates():
    target = escalated(
        {
            "alertname": "SystemdUnitsFailed",
            "severity": "warning",
            "service": "daniel-box",
        }
    )
    assert (
        inherited("group_by", target) == [["alertname", "escalated_from", "check"]] * 2
    )


def sample(matchers: list[str]) -> dict[str, str]:
    """One label set the `*_matchers` list selects."""
    labels = {}
    for matcher in matchers:
        found = MATCHER.match(matcher)
        assert found, matcher
        name, op, value = found.groups()
        if op == "!=":
            assert labels.get(name) != value, matcher
            continue
        if op == "=~":
            value = value.split("|")[0]
            if value.startswith(".+"):
                value = "Sample" + value[2:]
            assert re.fullmatch(r"[\w-]+", value), matcher
        else:
            assert op == "=", matcher
        labels[name] = value
    return labels


def test_every_inhibited_warning_stays_inhibited_once_it_escalates():
    warnings = {r["alert"] for r in alert_rules() if escalates(r)}
    held = set()
    for rule in rendered_alertmanager()["inhibit_rules"]:
        target = {"alertname": "SomeWarning", "severity": "warning", "service": "x"}
        target |= sample(rule["target_matchers"])
        if target["alertname"] == ESCALATION or (
            target["alertname"] != "SomeWarning" and target["alertname"] not in warnings
        ):
            continue
        source = sample(rule["source_matchers"])
        for label in rule.get("equal", []):
            source[label] = target[label] = target.get(label, f"same-{label}")
        assert inhibited(escalated(target), [source]), rule
        held.add(target["alertname"])
    assert {"HostCheckOverdue", "ScrapeTargetDown", "SomeWarning"} <= held


def test_an_escalation_with_another_equal_label_still_pages():
    pair = {"severity": "warning", "service": "daniel-box", "origin": "daniel-box"}
    source = {"alertname": "CheckNotReporting", "check": "aide-check", **pair}
    target = escalated({"alertname": "HostCheckOverdue", "check": "aide-check", **pair})
    other = escalated({"alertname": "HostCheckOverdue", "check": "unpaired", **pair})
    assert inhibited(target, [source])
    assert not inhibited(other, [source])
