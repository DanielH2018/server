"""The LAN must be exempt from UFW's SSH rate-limiter, and the exemption must sort above it.

The `DECIDED: the LAN is exempt` marker in `hosts/components/ssh-firewall/component.yml` has why.

ufw matches rules in order and takes the first hit, so an `allow` BELOW the `limit` rule is
inert: present in `ufw status`, changing nothing. The component therefore declares the LAN
allow `position: first` with a `before:` relation on the limit rule, which reconcile's ufw arm
checks on every run, and both rules `keep`, so no revert deletes them.

Run: uv run pytest hosts/tests/host_config/test_ssh_rate_limit_lan_exempt.py
"""

import re

from _helpers import REPO
from lib import yaml_fast
from lib.json_types import as_object

COMPONENT = REPO / "hosts" / "components" / "ssh-firewall" / "component.yml"
# Hardcoded, not read from group_vars: the point is that the rule is scoped to the LAN at all.
_LAN_ALLOW = re.compile(r"allow from \{\{ lan_subnet \}\} to any port 22 proto tcp")
_LIMIT = re.compile(r"limit 22(/tcp)?")


def ssh_limiter_problems(rules: list[dict]) -> list[str]:
    """Every reason these `ufw.rules` would still rate-limit SSH from the LAN; empty means clean."""
    allow = next((r for r in rules if _LAN_ALLOW.fullmatch(str(r.get("spec")))), None)
    limit = next((r for r in rules if _LIMIT.fullmatch(str(r.get("spec")))), None)
    if allow is None:
        return [
            "no ufw `allow` rule on port 22 scoped to {{ lan_subnet }}. Without it the "
            "`limit` rule rate-limits LAN hosts, and concurrent agent sessions livelock ssh."
        ]
    if limit is None:
        return [
            "no ufw `limit` rule on port 22 remains. If the limiter was removed entirely this "
            "guard no longer pins anything -- delete it or rewrite it deliberately."
        ]
    problems = []
    if allow.get("position") != "first":
        problems.append(
            "the LAN `allow` rule is not `position: first`. Every host already carries the "
            "`limit` rule, so an appended allow lands BELOW it and is inert."
        )
    if allow.get("before") != limit.get("id"):
        problems.append(
            "the LAN `allow` rule declares no `before:` relation on the `limit` rule, so "
            "reconcile never checks the order it depends on."
        )
    if not (allow.get("keep") and limit.get("keep")):
        problems.append(
            "the SSH rules are not both `keep`, so a revert could delete one and lock a "
            "remote host out."
        )
    return problems


def _rules() -> list[dict]:
    component: dict = as_object(
        yaml_fast.safe_load(COMPONENT.read_text()), "ssh-firewall component.yml"
    )
    return component["ufw"]["rules"]


def test_the_ssh_firewall_component_exempts_the_lan():
    assert ssh_limiter_problems(_rules()) == []


_ALLOW = {
    "id": "lan-ssh",
    "spec": "allow from {{ lan_subnet }} to any port 22 proto tcp",
    "keep": True,
    "position": "first",
    "before": "ssh-limit",
}
_LIMIT_RULE = {"id": "ssh-limit", "spec": "limit 22/tcp", "keep": True}


def test_an_allow_that_is_appended_is_flagged():
    appended = {k: v for k, v in _ALLOW.items() if k != "position"}
    problems = ssh_limiter_problems([appended, _LIMIT_RULE])
    assert any("not `position: first`" in p for p in problems), problems


def test_a_deletable_ssh_rule_is_flagged():
    problems = ssh_limiter_problems([_ALLOW, _LIMIT_RULE | {"keep": False}])
    assert any("not both `keep`" in p for p in problems), problems
