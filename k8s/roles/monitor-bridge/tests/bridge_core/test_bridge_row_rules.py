"""Each check row's rule in bridge-exporter.yaml follows from its row in the check table.

The rules file is hand-written, and this test joins it to `check_table.CHECKS`. For every row:

- exactly one rule selects its `check` label, with no `shadow` label;
- severity follows the `critical` column, and `service` names the thing checked, never the
  bridge (operator ruling 2026-10-23);
- the rule has `for: 10m` exactly when the row is `startup_grace`, a reachability gate or a row
  behind one (operator rulings 2026-10-31 and 2026-11-02).
  An in-body streak (`arr_queue`) holds one arm that a `for:` would widen to the whole row;
- `runbook_url` links the page the `runbook` column names. On `alert-runbooks` the anchor is
  the alert name, lowercased.

The rules that read no row, such as MonitorBridgeDown and BridgeCheckStale, are not checked here.

Run: uv run pytest k8s/roles/monitor-bridge/tests/bridge_core/test_bridge_row_rules.py
"""

import copy
import re
from collections.abc import Callable

import pytest
from check_table import CHECKS
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

RULES = K8S_ROLES / "observability" / "files" / "rules" / "bridge-exporter.yaml"
DOCS = "https://docs.daniel-hunter.com"
GRACE = "startup_grace"
# Two bridge cycles (operator ruling): a one-cycle blip must not fire.
GRACE_FOR = "10m"

GATES = {"wan_reachable": "WANUnreachable", "b2_reachable": "B2Unreachable"}


def groups() -> dict[str, list[dict]]:
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    return {group["name"]: group["rules"] for group in doc["groups"]}


def selecting(row: str, rule_groups: dict[str, list[dict]]) -> list[tuple[str, dict]]:
    """Each rule that selects `check="<row>"`, with the name of its group."""
    return [
        (name, rule)
        for name, rules in rule_groups.items()
        for rule in rules
        if f'check="{row}"' in rule["expr"]
    ]


def rule_of(row: str, rule_groups: dict[str, list[dict]]) -> dict:
    [(_, rule)] = selecting(row, rule_groups)
    return rule


def want_runbook_url(row, alert: str) -> str | None:
    if not row.runbook:
        return None
    anchor = (
        f"#{alert.lower()}"
        if row.runbook == "monitoring/alerting/alert-runbooks"
        else ""
    )
    return f"{DOCS}/{row.runbook}/{anchor}"


def row_problems(rule_groups: dict[str, list[dict]]) -> list[str]:
    """Why a row's rule does not follow the row, or [].

    Args:
        rule_groups: The parsed rules of bridge-exporter.yaml, keyed by group name.
    """
    problems = []
    for row in CHECKS:
        found = selecting(row.name, rule_groups)
        if len(found) != 1:
            problems.append(f"{row.name}: {len(found)} rules select it")
            continue
        [(_, rule)] = found
        labels, alert = rule["labels"], rule["alert"]
        severity = "critical" if row.critical else "warning"
        if labels.get("severity") != severity:
            problems.append(
                f"{row.name}: severity {labels.get('severity')}, not {severity}"
            )
        if labels.get("service") in {None, "", "monitor-bridge"}:
            problems.append(f"{row.name}: service must name the thing checked")
        if "shadow" in labels:
            problems.append(f"{row.name}: {alert} carries a shadow label")
        in_gate_family = row.is_gate or row.gate in GATES
        held = row.gate == GRACE or in_gate_family
        want_for = GRACE_FOR if held else None
        if rule.get("for") != want_for:
            problems.append(
                f"{row.name}: {alert} has for={rule.get('for')!r}, want {want_for!r}"
            )
        if row.is_gate and alert != GATES[row.name]:
            problems.append(
                f"{row.name}: the gate's rule is {alert}, not {GATES[row.name]}"
            )
        url, want_url = (
            rule["annotations"].get("runbook_url"),
            want_runbook_url(row, alert),
        )
        if url != want_url:
            problems.append(
                f"{row.name}: runbook_url {url!r}, the runbook column gives {want_url!r}"
            )
    return problems


def test_every_check_a_bridge_rule_selects_is_a_row():
    """`row_problems` walks the table, so it never looks at the rule of a row that is gone."""
    selected = {
        check
        for rules in groups().values()
        for rule in rules
        for check in re.findall(r'check="(\w+)"', rule["expr"])
    }
    assert "ha_repairs" in selected
    assert selected - {row.name for row in CHECKS} == set()


def test_every_rows_rule_follows_its_row():
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#Gates and hysteresis
    # fact: k8s/roles/monitor-bridge/CLAUDE.md#A new arm folds into an existing check; a new check needs one table row, one body and one rule
    assert row_problems(groups()) == []


def _set(key: str, value) -> Callable[[dict], None]:
    def mutate(rule: dict) -> None:
        rule[key] = value

    return mutate


def _label(key: str, value) -> Callable[[dict], None]:
    def mutate(rule: dict) -> None:
        if value is None:
            del rule["labels"][key]
        else:
            rule["labels"][key] = value

    return mutate


def _drop(key: str) -> Callable[[dict], None]:
    return lambda rule: rule.pop(key)


MUTATIONS = {
    "a grace rule loses its for": ("n8n", _drop("for")),
    "the WAN gate loses its for": ("wan_reachable", _drop("for")),
    "a WAN dependent gets a shorter for": ("discord", _set("for", "5m")),
    "an ungated rule gains a for": ("arr_queue", _set("for", "5m")),
    "service names the bridge": ("arr_queue", _label("service", "monitor-bridge")),
    "severity ignores critical": ("discord", _label("severity", "warning")),
    "a rule gains shadow": ("ha_repairs", _label("shadow", "true")),
    "a gate's rule is renamed": ("b2_reachable", _set("alert", "B2Down")),
    "runbook_url links another page": (
        "healthchecks_drift",
        lambda rule: rule["annotations"].update(
            runbook_url=f"{DOCS}/monitoring/alerting/alert-runbooks/"
        ),
    ),
    "a rule without a runbook column gains a runbook_url": (
        "ha_repairs",
        lambda rule: rule["annotations"].update(
            runbook_url=f"{DOCS}/monitoring/alerting/alert-runbooks/"
        ),
    ),
}


def new_problems_for(row: str, mutated: dict[str, list[dict]]) -> list[str]:
    """The problems naming `row` that `mutated` adds to those of the committed rules."""
    added = set(row_problems(mutated)) - set(row_problems(groups()))
    return sorted(p for p in added if p.startswith(f"{row}:"))


@pytest.mark.parametrize("case", sorted(MUTATIONS))
def test_a_rule_that_departs_from_its_row_is_flagged(case: str):
    row, mutate = MUTATIONS[case]
    rule_groups = copy.deepcopy(groups())
    mutate(rule_of(row, rule_groups))
    assert new_problems_for(row, rule_groups)
