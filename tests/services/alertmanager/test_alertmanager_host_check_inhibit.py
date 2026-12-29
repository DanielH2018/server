"""A `*NotReporting` alert inhibits `HostCheckOverdue` for the same check and origin.

`HostCheckOverdue` (`host-checks.yaml`, one rule per host) compares each check's timestamp with
the deadline the check declares, so it fires beside `CheckNotReporting` for a stale file. An
Alertmanager inhibit keyed on `check` and `origin` suppresses that duplicate, which lets the
catch-all page alone for a producer no host package lists. This module evaluates the
rendered `inhibit_rules` the way Alertmanager does: a target alert is muted while a source
alert fires whose `equal` labels match it, a label both lack counting as equal.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_host_check_inhibit.py
"""

import re

import pytest
from test_alertmanager_routing import (
    WARNING_RECEIVERS,
    reached,
    rendered_alertmanager,
    route_tree,
    rules_of,
)
from test_ups_on_battery_hold import scrape_and_evaluation, seconds

OVERDUE = "HostCheckOverdue"
MATCHER = re.compile(r'^(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"$')
# The stale arm of a NotReporting rule names its check as a selector literal.
STALE_ARM = re.compile(r'homelab_check_last_run_timestamp_seconds\{check="([^"]+)"')
HOSTS = ("daniel-box", "daniel-server", "daniel-pi0")


def _matcher(matcher: str, labels: dict[str, str]) -> bool:
    found = MATCHER.match(matcher)
    if found is None:
        raise AssertionError(f"the evaluator cannot read matcher {matcher!r}; teach it")
    name, op, value = found.groups()
    actual = labels.get(name, "")
    if op == "=":
        return actual == value
    if op == "!=":
        return actual != value
    if op == "=~":
        return re.fullmatch(value, actual) is not None
    return re.fullmatch(value, actual) is None


def _selects(rule: dict, side: str, labels: dict[str, str]) -> bool:
    """Whether `labels` matches the `side` (`source` or `target`) of an inhibit rule, in
    either the `*_matchers` form or the older `*_match`/`*_match_re` maps."""
    matchers = rule.get(f"{side}_matchers", [])
    exact = rule.get(f"{side}_match", {})
    regex = rule.get(f"{side}_match_re", {})
    if not (matchers or exact or regex):
        return False
    return (
        all(_matcher(m, labels) for m in matchers)
        and all(labels.get(k, "") == v for k, v in exact.items())
        and all(re.fullmatch(v, labels.get(k, "")) for k, v in regex.items())
    )


def inhibited(target: dict[str, str], firing: list[dict[str, str]]) -> bool:
    """Whether Alertmanager mutes `target` while every alert in `firing` fires."""
    for rule in rendered_alertmanager()["inhibit_rules"]:
        if not _selects(rule, "target", target):
            continue
        for source in firing:
            if source is target or not _selects(rule, "source", source):
                continue
            if all(
                source.get(k, "") == target.get(k, "") for k in rule.get("equal", [])
            ):
                return True
    return False


def overdue_rules() -> list[dict]:
    rules = [r for r in rules_of("host-checks.yaml") if r["alert"] == OVERDUE]
    assert len(rules) == 4, [r["labels"]["service"] for r in rules]
    return rules


def overdue_alert(check: str, origin: str) -> dict[str, str]:
    """The labels HostCheckOverdue fires with for `check` on `origin`: its rule's labels plus
    the series labels the `> on (check, origin)` comparison keeps from the timestamp."""
    [rule] = [r for r in overdue_rules() if r["labels"]["service"] == origin]
    return {
        "alertname": OVERDUE,
        **rule["labels"],
        "check": check,
        "origin": origin,
        "job": "node-pi" if origin == "daniel-pi0" else "node",
        "instance": f"{origin}:9100",
    }


def _silent(alert: str, check: str, origin: str) -> dict[str, str]:
    return {
        "alertname": alert,
        "check": check,
        "origin": origin,
        "service": origin,
        "severity": "warning",
    }


def named_not_reporting() -> dict[str, dict[str, str]]:
    """Each NotReporting alert that names its own check, keyed `<alert>/<origin>`."""
    named = {}
    for rule in rules_of("host-checks.yaml"):
        if not rule["alert"].endswith("NotReporting"):
            continue
        found = STALE_ARM.search(rule["expr"])
        assert found, rule["alert"]
        origin = rule["labels"]["service"]
        named[f"{rule['alert']}/{origin}"] = _silent(rule["alert"], found[1], origin)
    return named


SILENT = {
    **named_not_reporting(),
    **{
        f"CheckNotReporting/{host}": _silent("CheckNotReporting", "ucf-dist", host)
        for host in HOSTS
    },
}


@pytest.mark.parametrize("name", sorted(SILENT))
def test_a_not_reporting_alert_inhibits_the_duplicate_overdue(name):
    # Non-vacuity for `named_not_reporting`.
    assert "ClaudeTriagePollNotReporting/daniel-box" in SILENT
    source = SILENT[name]
    target = overdue_alert(source["check"], source["origin"])
    assert inhibited(target, [source, target])


@pytest.mark.parametrize(
    ("check", "origin"),
    [("a-producer-no-package-lists", "daniel-box"), ("ucf-dist", "daniel-server")],
    ids=["another-check", "another-origin"],
)
def test_an_overdue_check_still_pages_beside_another_checks_not_reporting(
    check: str, origin: str
):
    source = SILENT["CheckNotReporting/daniel-box"]
    target = overdue_alert(check, origin)
    assert not inhibited(target, [source, target])
    assert [r["receiver"] for r in reached(route_tree(), target)] == WARNING_RECEIVERS


def test_host_check_overdue_holds_past_another_groups_first_evaluation():
    # CheckNotReporting is in another rule group, so it starts firing up to one evaluation
    # interval after HostCheckOverdue crosses. A shorter hold sends the target's page before the
    # inhibit's source exists.
    _, evaluation = scrape_and_evaluation()
    holds = {r["labels"]["service"]: seconds(r["for"]) for r in overdue_rules()}
    assert {host: hold for host, hold in holds.items() if hold <= evaluation} == {}
