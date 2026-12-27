"""The workload-service override table names exactly the rendered workloads with no tag label.

observability's `files/rules/workload-service.yaml` resolves a Deployment's or a DaemonSet's
deploy tag from its `homelab/role` label first, and falls back to a literal override table for
the workloads that carry none. A workload the table misses lands in `service="unmapped"`, and
an entry for a workload that is gone or labelled is dead text that still looks like coverage.

So the table is derived here, not trusted. Every k8s role renders through
`_k8s_render.rendered_docs`, and the table must map exactly the Deployments and DaemonSets
that render with no label, each to its own role.
"""

import re

import pytest

from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from renderer.template_filters.role_label import ROLE_LABEL

RULES = K8S_ROLES / "observability" / "files" / "rules" / "workload-service.yaml"
WORKLOAD_KINDS = {"Deployment": "deployment", "DaemonSet": "daemonset"}

# The rule that maps each kind, by its recorded name.
RECORDS = {
    "homelab:deployment_service:info": "deployment",
    "homelab:daemonset_service:info": "daemonset",
}

# The workload label must name the kind its metric does.
OVERRIDE = re.compile(
    r"label_replace\(kube_(deployment|daemonset)_status_\w+"
    r'\{namespace="([^"]+)", \1="([^"]+)"\}, '
    r'"service", "([^"]+)", "", ""\)'
)

# The resolution steps of one rule, which `or on(namespace, <kind>)` joins in order.
STEP_SEPARATOR = re.compile(r"\bor\s+on\s*\(\s*namespace\s*,\s*\w+\s*\)")

# A step that maps every workload it selects, so no entry after it is ever reached.
FALLBACK = re.compile(r'"service", "(k3s|unmapped)"')
PROMQL_COMMENT = re.compile(r"#.*")

MUST_FIND = frozenset(
    {
        ("deployment", "homelab", "authelia"),
        ("deployment", "homelab", "nut"),
        ("deployment", "homelab", "pihole-2"),
    }
)


def unlabelled_workloads(docs) -> dict[tuple[str, str, str], str]:
    """Each rendered Deployment and DaemonSet that reaches the cluster with no tag label.

    Returns:
        `(kind, namespace, name)` keys, with the kind lowercased as kube-state-metrics labels
        it, mapped to the role that renders the workload.
    """
    found = {}
    for role, _, doc in docs:
        kind = WORKLOAD_KINDS.get(doc.get("kind"))
        if kind is None:
            continue
        meta = doc["metadata"]
        if ROLE_LABEL in (meta.get("labels") or {}):
            continue
        found[(kind, meta["namespace"], meta["name"])] = role
    return found


def override_table(doc: dict) -> dict[tuple[str, str, str], str]:
    """`(kind, namespace, name)` to service for each override entry Prometheus applies.

    Reads each mapping rule's `expr` in step order, the order `or` resolves in. An entry
    Prometheus never applies is left out, so its workload reads as missing from the table: one in
    a comment, one in the other kind's rule, one after a `k3s` or `unmapped` fallback step, and a
    second entry for a workload.
    """
    table: dict[tuple[str, str, str], str] = {}
    for group in doc.get("groups") or []:
        for rule in group.get("rules") or []:
            rule_kind = RECORDS.get(rule.get("record"))
            expr = PROMQL_COMMENT.sub("", str(rule.get("expr", "")))
            for step in STEP_SEPARATOR.split(expr):
                for kind, namespace, name, service in OVERRIDE.findall(step):
                    if kind == rule_kind:
                        table.setdefault((kind, namespace, name), service)
                if FALLBACK.search(step):
                    break
    return table


def override_problems(table: dict, unlabelled: dict) -> list[str]:
    """A problem for each workload the table and the render disagree on."""
    problems = [
        f"{kind}/{namespace}/{name} renders from role {role} with no {ROLE_LABEL} label "
        f'and has no override entry, so it maps to service="unmapped". Add a label_replace '
        f'mapping it to "{role}" in {RULES.name}.'
        for (kind, namespace, name), role in sorted(unlabelled.items())
        if (kind, namespace, name) not in table
    ]
    problems += [
        f"{kind}/{namespace}/{name}: the table maps it to {table[key]!r}, and role "
        f"{unlabelled[key]!r} renders it"
        for key in sorted(table.keys() & unlabelled.keys())
        if table[key] != unlabelled[key]
        for kind, namespace, name in [key]
    ]
    problems += [
        f"{kind}/{namespace}/{name}: the table maps it, and no rendered workload without "
        f"the {ROLE_LABEL} label has that name. Remove the entry."
        for kind, namespace, name in sorted(table.keys() - unlabelled.keys())
    ]
    return problems


def test_the_override_table_is_clean_on_the_render():
    unlabelled = unlabelled_workloads(rendered_docs())
    missing = MUST_FIND - unlabelled.keys()
    assert not missing, (
        f"the derivation no longer finds {sorted(missing)}, so it is checking less than the "
        "table it guards"
    )
    table = override_table(
        as_object(yaml_fast.safe_load(RULES.read_text()), "workload-service.yaml")
    )
    problems = override_problems(table, unlabelled)
    assert not problems, "\n".join(problems)


def test_a_rendered_workload_missing_from_the_table_is_flagged():
    unlabelled = {
        ("deployment", "homelab", "authelia"): "authelia",
        ("deployment", "homelab", "newcomer"): "newcomer",
    }
    table = {("deployment", "homelab", "authelia"): "authelia"}
    problems = override_problems(table, unlabelled)
    assert len(problems) == 1 and "deployment/homelab/newcomer" in problems[0], problems


def test_an_entry_naming_the_wrong_role_or_no_workload_is_flagged():
    unlabelled = {("deployment", "homelab", "pihole-2"): "pihole"}
    table = {
        ("deployment", "homelab", "pihole-2"): "pihole-2",
        ("deployment", "homelab", "retired"): "retired",
    }
    problems = override_problems(table, unlabelled)
    assert any("pihole-2: the table maps it to 'pihole-2'" in p for p in problems), (
        problems
    )
    assert any(
        "deployment/homelab/retired: the table maps it" in p for p in problems
    ), problems


@pytest.mark.parametrize("fallback", ["k3s", "unmapped"])
def test_an_entry_prometheus_never_applies_is_not_in_the_table(fallback):
    entry = (
        'label_replace(kube_{0}_status_x{{namespace="homelab", {0}="{1}"}}, '
        '"service", "nut", "", "")'
    )
    steps = [
        entry.format("deployment", "applied"),
        entry.format("daemonset", "wrong-kind"),
        f'label_replace(kube_x, "service", "{fallback}", "", "")',
        entry.format("deployment", "after-the-fallback"),
    ]
    rule = {
        "record": "homelab:deployment_service:info",
        "expr": " or on(namespace, deployment) ".join(steps),
    }
    assert override_table({"groups": [{"rules": [rule]}]}) == {
        ("deployment", "homelab", "applied"): "nut"
    }
