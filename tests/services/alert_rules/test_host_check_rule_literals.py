"""The `ClaudeCgroupNotReporting` pairs in hosts.yaml follow the inventory.

A rule file is never Jinja, so the hosts and cgroups the rule expects are its matchers. The
thresholds beside them carry their reasons as `DECIDED:` markers in `hosts.yaml` itself.

Run: uv run pytest tests/services/alert_rules/test_host_check_rule_literals.py
"""

from lib.estate import host_vars
from lib.host_alerts import selectors
from validate.validate_lib.host_rules import inventory_hosts, jobs_of
from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object
from _setup_render import CLAUDE_CODE
from docs.fragment_readers import hosts_listing_component

RULES = K8S_ROLES / "observability" / "files" / "rules" / "hosts.yaml"


def rules_named(alert: str) -> list[dict]:
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [group] = doc["groups"]
    found = [r for r in group["rules"] if r["alert"] == alert]
    assert found, alert
    return found


def test_the_cgroup_pairs_follow_the_inventory():
    """Every host listing claude-code requires fleet, and claude-rc only where its RC unit runs.

    `ClaudeCgroupNotReporting` names its pairs in matchers, so this is what makes them follow the
    inventory: a host that gains Claude Code without a rule is a writer nothing checks, and a host
    whose RC unit is switched off would page for a cgroup it legitimately lacks.
    """
    # fact: k8s/roles/node-exporter/CLAUDE.md#The textfile collector directory
    defaults: dict = as_object(
        yaml_fast.safe_load((CLAUDE_CODE / "defaults" / "main.yml").read_text()),
        "defaults/main.yml",
    )
    rc_default = defaults["claude_code_rc_enabled"]
    derived = set()
    for name in hosts_listing_component("claude-code"):
        host = host_vars(name)
        derived.add((name, "fleet"))
        if host.get("claude_code_rc_enabled", rc_default):
            derived.add((name, "claude-rc"))
    assert derived == {
        ("daniel-box", "claude-rc"),
        ("daniel-box", "fleet"),
        ("daniel-server", "fleet"),
    }
    got = {
        (host, selector.value("cgroup"))
        for rule in rules_named("ClaudeCgroupNotReporting")
        for selector in selectors(rule["expr"])
        if selector.value("cgroup")
        for host in selector.hosts(jobs_of(inventory_hosts()))
    }
    assert got == derived
