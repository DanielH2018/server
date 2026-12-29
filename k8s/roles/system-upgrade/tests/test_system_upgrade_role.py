"""The `system-upgrade` role's render: the three Plans, the gate's grants, the pins (H6.1b).

Run: uv run pytest k8s/roles/system-upgrade/tests/test_system_upgrade_role.py
"""

import hashlib
import json
import re

import pytest
from _k8s_render import render_role_template

from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import role_defaults
from lib.repo_paths import K8S_ROLES

ROLE = K8S_ROLES / "system-upgrade"
DEFAULTS: dict = as_object(
    yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text()),
    "defaults/main.yml",
)
GATED = ("plan-k3s-server.yaml", "plan-k3s-agent.yaml")
PI_PLAN = "plan-k3s-pi.yaml"
PLANS = (*GATED, PI_PLAN)
NO_NODE = "no-node-selected"
GATES = "/host/usr/lib/homelab/k3s_gates.py"


def _plan(template: str, nodes=None) -> dict:
    overrides = {} if nodes is None else {"system_upgrade_nodes": nodes}
    return as_object(
        yaml_fast.safe_load(
            render_role_template("system-upgrade", template, overrides)
        ),
        template,
    )


def _clause(plan: dict, key: str) -> dict:
    [clause] = [
        c for c in plan["spec"]["nodeSelector"]["matchExpressions"] if c["key"] == key
    ]
    return clause


def _rendered(name: str) -> list[dict]:
    text = render_role_template("system-upgrade", name)
    return [as_object(d, name) for d in yaml_fast.safe_load_all(text) if d]


def _upstream(name: str) -> list[dict]:
    text = (ROLE / "files" / "upstream" / name).read_text()
    return [as_object(d, name) for d in yaml_fast.safe_load_all(text) if d]


def _patch(name: str) -> dict:
    return as_object(
        yaml_fast.safe_load((ROLE / "files" / "patches" / name).read_text()), name
    )


@pytest.mark.parametrize("template", PLANS)
def test_every_plan_renders_the_pin_and_names_the_gate_account(template):
    plan = _plan(template)
    assert plan["spec"]["version"] == DEFAULTS["k3s_version"]
    assert plan["spec"]["serviceAccountName"] == "k3s-plan"
    assert plan["spec"]["concurrency"] == 1
    # No cordon and no drain: a failed Job would leave a cordoned node cordoned.
    assert not {"cordon", "drain"} & set(plan["spec"])


@pytest.mark.parametrize("template", GATED)
def test_an_empty_node_list_selects_no_node_and_a_named_node_selects_it(template):
    assert _clause(_plan(template, []), "kubernetes.io/hostname")["values"] == [NO_NODE]
    assert _clause(_plan(template, ["daniel-box"]), "kubernetes.io/hostname")[
        "values"
    ] == ["daniel-box"]
    assert DEFAULTS["system_upgrade_nodes"] == ["daniel-box", "daniel-server"]


@pytest.mark.parametrize("template", PLANS)
def test_the_pause_label_excludes_a_node(template):
    clause = _clause(_plan(template), "homelab/k3s-upgrade-paused")
    assert clause["operator"] == "DoesNotExist"


def test_the_server_selects_the_control_plane_and_the_agent_does_not():
    server = _clause(_plan(PLANS[0]), "node-role.kubernetes.io/control-plane")
    agent = _clause(_plan(PLANS[1]), "node-role.kubernetes.io/control-plane")
    assert (server["operator"], server["values"]) == ("In", ["true"])
    assert agent["operator"] == "DoesNotExist"


def test_the_two_plans_run_the_gate_in_their_own_mode():
    for template, mode in zip(GATED, ("server", "agent"), strict=True):
        prepare = _plan(template)["spec"]["prepare"]
        assert prepare["args"] == [GATES, mode, "--host-root", "/host"]
        # SUC mounts the host's root into this container.
        assert "@sha256:" in prepare["image"]


def test_the_agent_deadline_covers_the_server_plus_longhorns_recovery():
    server = _plan(PLANS[0])["spec"]["jobActiveDeadlineSecs"]
    agent = _plan(PLANS[1])["spec"]["jobActiveDeadlineSecs"]
    env = _patch("system-upgrade-controller-env.yaml")["data"]
    assert agent >= server + 1800
    # 0 is no cap. A cap would also end daniel-pi5's Job, whose Plan asks for no deadline.
    assert env["SYSTEM_UPGRADE_JOB_ACTIVE_DEADLINE_SECONDS_MAX"] == "0"
    assert int(env["SYSTEM_UPGRADE_JOB_ACTIVE_DEADLINE_SECONDS"]) == server
    assert (server, agent) == (
        DEFAULTS["system_upgrade_server_deadline_secs"],
        DEFAULTS["system_upgrade_agent_deadline_secs"],
    )
    found, problems = role_defaults(["system-upgrade"])
    assert problems == []
    timeout = re.fullmatch(r"(\d+)m", found["system-upgrade"].timeout or "")
    assert timeout is not None, "the Kustomization timeout is whole minutes"
    assert int(timeout[1]) * 60 > agent


def test_the_gate_account_reads_what_the_gates_read_and_nothing_more():
    docs = {(d["kind"], d["metadata"]["name"]): d for d in _rendered("rbac.yaml")}
    assert set(docs) == {
        ("ServiceAccount", "k3s-plan"),
        ("ClusterRole", "k3s-plan-gate"),
        ("ClusterRoleBinding", "k3s-plan-gate"),
        ("Role", "k3s-plan-kube-system"),
        ("RoleBinding", "k3s-plan-kube-system"),
    }
    cluster = docs[("ClusterRole", "k3s-plan-gate")]["rules"]
    assert {
        (g, r, tuple(rule["verbs"]))
        for rule in cluster
        for g in rule["apiGroups"]
        for r in rule["resources"]
    } == {
        ("", "nodes", ("get", "list")),
        ("longhorn.io", "volumes", ("get", "list")),
        ("longhorn.io", "backups", ("get", "list")),
        ("upgrade.cattle.io", "plans", ("get", "list")),
    }
    kube_system = docs[("Role", "k3s-plan-kube-system")]
    assert kube_system["metadata"]["namespace"] == "kube-system"
    assert {
        (rule["apiGroups"][0], rule["resources"][0], tuple(rule["resourceNames"]))
        for rule in kube_system["rules"]
    } == {
        ("apps", "deployments", ("coredns",)),
        ("coordination.k8s.io", "leases", ("kube-controller-manager",)),
    }
    assert all(rule["verbs"] == ["get"] for rule in kube_system["rules"])
    for key in (
        ("ClusterRoleBinding", "k3s-plan-gate"),
        ("RoleBinding", "k3s-plan-kube-system"),
    ):
        assert docs[key]["subjects"] == [
            {
                "kind": "ServiceAccount",
                "name": "k3s-plan",
                "namespace": "system-upgrade",
            }
        ]
        assert docs[key]["roleRef"]["name"] == key[1]


def denies_all_ingress(policy: dict) -> bool:
    """Whether `policy` selects every pod, governs Ingress and allows none (ADR-0009)."""
    spec = policy.get("spec", {})
    return (
        spec.get("podSelector") == {}
        and spec.get("policyTypes") == ["Ingress"]
        and not spec.get("ingress")
    )


def test_the_namespace_denies_all_ingress():
    [policy] = _rendered("networkpolicy.yaml")
    assert policy["metadata"] == {
        "name": "default-deny-ingress",
        "namespace": "system-upgrade",
    }
    assert denies_all_ingress(policy)


def test_a_policy_that_allows_ingress_or_drops_the_type_is_flagged():
    [policy] = _rendered("networkpolicy.yaml")
    assert not denies_all_ingress(
        {**policy, "spec": {**policy["spec"], "ingress": [{}]}}
    )
    assert not denies_all_ingress(
        {**policy, "spec": {**policy["spec"], "policyTypes": []}}
    )
    assert not denies_all_ingress(
        {
            **policy,
            "spec": {**policy["spec"], "podSelector": {"matchLabels": {"a": "b"}}},
        }
    )


def test_the_controller_patch_holds_the_image_pin():
    [container] = _patch("system-upgrade-controller.yaml")["spec"]["template"]["spec"][
        "containers"
    ]
    assert container["image"] == DEFAULTS["system_upgrade_controller_image"]
    assert "@sha256:" in container["image"]
    # The tag is the vendored manifest's version, which a Renovate image bump alone would move.
    tag = DEFAULTS["system_upgrade_controller_image"].split("@")[0].split(":")[1]
    assert tag == DEFAULTS["system_upgrade_controller_version"]
    [vendored] = [
        d
        for d in _upstream("system-upgrade-controller.yaml")
        if d["kind"] == "Deployment"
    ]
    [upstream_container] = vendored["spec"]["template"]["spec"]["containers"]
    assert upstream_container["image"].split(":")[1] == tag
    # The patch replaces the vendored tag-only image only while the container names match.
    assert upstream_container["name"] == container["name"]


def test_a_change_to_the_controllers_environment_rolls_its_pod():
    data = _patch("system-upgrade-controller-env.yaml")["data"]
    template = _patch("system-upgrade-controller.yaml")["spec"]["template"]
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    assert template["metadata"]["annotations"]["checksum/controller-env"] == digest
