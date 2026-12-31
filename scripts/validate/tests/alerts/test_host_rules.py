"""`scripts/validate/validate_lib/host_rules.py`: each host rule reaches the hosts it names.

Run: uv run pytest scripts/validate/tests/alerts/test_host_rules.py
"""

from lib.host_alerts import HOST_SERVICE, TARGET_SERVICE
from validate.alert_conventions import RULES_DIR
from validate.validate_lib.host_rules import (
    Host,
    alert_problems,
    directives,
    host_rule_problems,
    inventory_hosts,
)

HOSTS = {
    "daniel-box": Host("node", 3600, frozenset({"aide-scan"}), {"link": "eno1"}),
    "daniel-pi0": Host("node-pi", 90000, frozenset(), {}),
}


def _rule(expr: str, service: str = HOST_SERVICE) -> dict:
    return {"alert": "A", "expr": expr, "labels": {"service": service}}


def test_every_shipped_host_rule_reaches_the_hosts_it_names_is_clean():
    named = directives((RULES_DIR / "host-checks.yaml").read_text())
    assert named["HostReconcileFailed"] == ["all"]
    assert host_rule_problems(RULES_DIR) == []


def test_an_inventory_host_missing_from_the_host_table_is_flagged():
    problems = host_rule_problems(RULES_DIR, inventory=[*inventory_hosts(), "new-host"])
    assert problems == [
        "new-host is an inventory host and observability_expected_hosts does not list it"
    ]


def test_a_new_host_that_no_rule_matcher_admits_is_flagged():
    hosts = inventory_hosts()
    hosts["new-host"] = Host("node", 7200, frozenset({"aide-scan"}), {})
    problems = host_rule_problems(RULES_DIR, hosts=hosts)
    # A matcher that lists hosts, and a threshold written for one limit.
    assert any("AideCheckFailed" in p and "new-host" in p for p in problems)
    assert any("pages new-host after 3600s" in p for p in problems)
    # A rule that selects by job already covers it.
    assert not any("/HostReconcileFailed:" in p for p in problems)


def test_an_absent_arm_that_skips_a_host_is_flagged():
    rules = [
        _rule('up{job=~"node.*"} == 0'),
        _rule('absent(up{origin="daniel-box"})', "daniel-box"),
    ]
    assert alert_problems("f", "A", rules, ["all"], HOSTS) == [
        "f/A: the absent arm of up is not read for daniel-pi0, which `# hosts: all` names"
    ]


def test_a_templated_rule_that_drops_origin_or_names_no_hosts_is_flagged():
    problems = alert_problems(
        "f", "A", [_rule('sum by (instance) (up{job="node"}) == 0')], [], HOSTS
    )
    assert "`by (instance)` drops origin" in problems[0]
    assert "needs a `# hosts:` comment" in problems[1]


def test_another_hosts_link_device_is_flagged():
    rule = _rule('node_network_up{device="eth0",origin="daniel-box"} == 0')
    assert alert_problems("f", "A", [rule], ["{host_var: link}"], HOSTS) == [
        "f/A: reads device 'eth0' of daniel-box, whose link is 'eno1'"
    ]


def test_a_rule_copied_once_per_host_is_flagged():
    rules = [
        _rule(f'up{{origin="{host}"}} == 0', host)
        for host in ("daniel-box", "daniel-pi0")
    ]
    [problem] = alert_problems("f", "A", rules, [], HOSTS)
    assert "differ only in the host they name" in problem


def test_a_service_template_other_than_the_host_one_is_flagged():
    rule = _rule("up == 0", "{{ $labels.machine }}")
    [problem] = alert_problems("f", "A", [rule], [], HOSTS)
    assert "a rule may use" in problem


def test_the_probe_targets_service_over_a_probe_job_is_clean():
    rule = _rule('probe_success{job="blackbox-extra"} == 0', TARGET_SERVICE)
    assert alert_problems("f", "A", [rule], [], HOSTS) == []


def test_the_probe_targets_service_over_another_job_is_flagged():
    rule = _rule('probe_success{job="node"} == 0', TARGET_SERVICE)
    [problem] = alert_problems("f", "A", [rule], [], HOSTS)
    assert "over a blackbox probe job" in problem
