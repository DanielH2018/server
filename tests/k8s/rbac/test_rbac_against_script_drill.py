"""The drill's rendered RBAC grants every call its script makes (H2.3d).

`test_rbac_against_script.py` holds the derivation's own cases and the drill as its named member.
This file holds the case for the real role: the Roles and the ClusterRole that
`k8s/roles/longhorn-restore-drill/templates/rbac.yaml.j2` renders against the set the
real script derives, and the red half that drops `watch` on volumes. The admission policy
that narrows the PV, Volume, PVC and pod grants past what RBAC can is held to the same derived
set.

Run: uv run pytest tests/k8s/rbac/test_rbac_against_script_drill.py
"""

import re

from _k8s_render import render_role_template
from _script_rbac import grants, missing, shell_needs
from _shell_render import render_shell_script
from lib import yaml_fast
from lib.json_types import as_object

DRILL_NAMESPACES = {"$PVC_NS": "homelab", "$STATE_NS": "homelab"}
DRILL_TEMPLATE = ("k8s", "longhorn-restore-drill", "longhorn-restore-drill.sh.j2")


def _drill_script() -> str:
    """The real script, with the stamp ConfigMap's name read off its own assignment.

    The script holds the name in `$STATE_CM`, and a name held in a variable cannot be checked
    against a `resourceNames` rule, so the one assignment is substituted into the calls.
    """
    script = render_shell_script(*DRILL_TEMPLATE)
    match = re.search(r'^STATE_CM="([^"]+)"$', script, re.M)
    assert match, "the drill no longer assigns STATE_CM literally — update this reader"
    return script.replace('"$STATE_CM"', match.group(1))


def test_the_drill_role_grants_every_call_its_script_makes() -> None:
    """H2.3d: the rendered Roles and ClusterRole hold the set the real script derives."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#What the drill is and what it writes (the autonomous-role contract)
    script = _drill_script()
    docs: list[dict] = [
        as_object(doc, "rbac.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "rbac.yaml.j2")
        )
        if doc
    ]
    needs = shell_needs(script, DRILL_NAMESPACES)
    assert len(needs) > 10, "the derivation read the script as nearly empty"
    granted = grants(docs, "homelab", "longhorn-restore-drill")
    assert missing(needs, granted) == []


def test_a_drill_role_without_the_volume_delete_wait_is_flagged() -> None:
    """Red half: drop `watch` on volumes, and kubectl skips the teardown wait without an error."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#What the drill is and what it writes (the autonomous-role contract)
    script = _drill_script()
    docs: list[dict] = [
        as_object(doc, "rbac.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "rbac.yaml.j2")
        )
        if doc
    ]
    for doc in docs:
        for rule in doc.get("rules", []):
            if rule["resources"] == ["volumes"]:
                rule["verbs"] = [v for v in rule["verbs"] if v != "watch"]
    gaps = missing(
        shell_needs(script, DRILL_NAMESPACES),
        grants(docs, "homelab", "longhorn-restore-drill"),
    )
    assert any(gap[2:4] == ("volumes", "watch") for gap in gaps), gaps


# The admission operation each write verb arrives as.
ADMISSION_OPERATIONS = {
    "create": "CREATE",
    "patch": "UPDATE",
    "update": "UPDATE",
    "delete": "DELETE",
}


def _admission_policy() -> tuple[dict, dict]:
    docs: list[dict] = [
        as_object(doc, "admission-policy.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "admission-policy.yaml.j2")
        )
        if doc
    ]
    by_kind = {doc["kind"]: doc for doc in docs}
    return by_kind["ValidatingAdmissionPolicy"], by_kind[
        "ValidatingAdmissionPolicyBinding"
    ]


# The kinds RBAC grants writes on with no name scope, as (API group, resource).
UNSCOPED_WRITES = {
    ("", "persistentvolumes"),
    ("", "persistentvolumeclaims"),
    ("", "pods"),
    ("longhorn.io", "volumes"),
}


def test_the_admission_policy_matches_every_pv_and_pod_write_the_script_makes() -> None:
    """A PV, Volume, PVC or pod write the policy does not match reaches the API on RBAC alone."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; a test evaluates its CEL
    policy, _ = _admission_policy()
    writes = {
        (group, resource, ADMISSION_OPERATIONS[verb])
        for _, group, resource, verb, _ in shell_needs(
            _drill_script(), DRILL_NAMESPACES
        )
        if (group, resource) in UNSCOPED_WRITES and verb in ADMISSION_OPERATIONS
    }
    assert {(group, resource) for group, resource, _ in writes} == UNSCOPED_WRITES, (
        writes
    )
    matched = {
        (group, resource, operation)
        for rule in policy["spec"]["matchConstraints"]["resourceRules"]
        for group in rule["apiGroups"]
        for resource in rule["resources"]
        for operation in rule["operations"]
    }
    assert writes - matched == set()


def test_the_admission_policy_denies_for_the_drill_service_account_alone() -> None:
    """The policy refuses, never only audits, and only the identity rbac.yaml.j2 binds meets it."""
    # fact: k8s/roles/longhorn-restore-drill/CLAUDE.md#An admission policy narrows the drill's writes; a test evaluates its CEL
    policy, binding = _admission_policy()
    rbac: list[dict] = [
        as_object(doc, "rbac.yaml")
        for doc in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "rbac.yaml.j2")
        )
        if doc
    ]
    account = next(doc for doc in rbac if doc["kind"] == "ServiceAccount")["metadata"]
    username = f"system:serviceaccount:{account['namespace']}:{account['name']}"
    assert [c["expression"] for c in policy["spec"]["matchConditions"]] == [
        f"request.userInfo.username == '{username}'"
    ]
    assert binding["spec"]["policyName"] == policy["metadata"]["name"]
    assert binding["spec"]["validationActions"] == ["Deny"]
