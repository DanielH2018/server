"""The policy lifts the lost-node time limit from instance-manager pods and from nothing else.

cel-rust has neither `transformList` nor `JSONPatch`, so these tests hold the shape of the
rendered expression and evaluate only the predicate inside it. A change to anything outside the
predicate needs a real API server to prove it: `scripts/validate/cluster_dry_run.py` skips this
kind.
"""

import re

import cel
import pytest
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

UPSTREAM = K8S_ROLES / "longhorn" / "files" / "upstream" / "longhorn.yaml"
EXPRESSION = re.compile(
    r"object\.spec\.tolerations\.transformList\(i, t, (?P<expires>.+), "
    r"JSONPatch\{op: 'remove', "
    r"path: '/spec/tolerations/' \+ string\(i\) \+ '/tolerationSeconds'\}\)"
)


def _toleration(key: str, **fields: object) -> dict:
    return {"key": key, "operator": "Exists", "effect": "NoExecute", **fields}


NOT_READY = _toleration("node.kubernetes.io/not-ready", tolerationSeconds=300)
UNREACHABLE = _toleration("node.kubernetes.io/unreachable", tolerationSeconds=300)


def _objects() -> dict[str, dict]:
    text = render_role_template("longhorn", "instance-manager-tolerations.yaml")
    docs: list[dict] = [as_object(d, "policy") for d in yaml_fast.safe_load_all(text)]
    return {d["kind"]: d for d in docs}


def _loses_its_limit(toleration: dict) -> bool:
    policy = _objects()["MutatingAdmissionPolicy"]
    (mutation,) = policy["spec"]["mutations"]
    assert mutation["patchType"] == "JSONPatch"
    match = EXPRESSION.fullmatch(mutation["jsonPatch"]["expression"])
    assert match, mutation
    return cel.evaluate(match["expires"], {"t": toleration})


@pytest.mark.parametrize("toleration", [NOT_READY, UNREACHABLE])
def test_a_lost_node_limit_is_removed(toleration: dict):
    assert _loses_its_limit(toleration)


@pytest.mark.parametrize(
    "toleration",
    [
        _toleration("node.kubernetes.io/unreachable"),
        {**NOT_READY, "effect": "NoSchedule"},
        _toleration("homelab/host", tolerationSeconds=60),
        {"operator": "Exists", "effect": "NoExecute", "tolerationSeconds": 60},
        {"key": NOT_READY["key"], "operator": "Exists", "tolerationSeconds": 60},
    ],
    ids=["no-limit", "other-effect", "other-key", "no-key", "no-effect"],
)
def test_any_other_toleration_is_left_alone(toleration: dict):
    # fact: k8s/roles/longhorn/CLAUDE.md#An instance-manager pod has no time limit on a lost node, and the operator deletes the policy
    assert not _loses_its_limit(toleration)


def test_only_a_created_instance_manager_pod_matches():
    text = UPSTREAM.read_text()
    upstream: list[dict] = [
        d for d in yaml_fast.safe_load_all(text) if isinstance(d, dict)
    ]
    (network_policy,) = [
        d
        for d in upstream
        if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "instance-manager"
    ]
    assert _objects()["MutatingAdmissionPolicy"]["spec"]["matchConstraints"] == {
        "namespaceSelector": {
            "matchLabels": {
                "kubernetes.io/metadata.name": network_policy["metadata"]["namespace"]
            }
        },
        "objectSelector": network_policy["spec"]["podSelector"],
        "resourceRules": [
            {
                "apiGroups": [""],
                "apiVersions": ["v1"],
                "resources": ["pods"],
                "operations": ["CREATE"],
            }
        ],
    }


def test_a_failing_expression_never_refuses_the_pod():
    assert _objects()["MutatingAdmissionPolicy"]["spec"]["failurePolicy"] == "Ignore"


def test_the_binding_puts_the_policy_in_force():
    objects = _objects()
    assert objects["MutatingAdmissionPolicyBinding"]["spec"] == {
        "policyName": objects["MutatingAdmissionPolicy"]["metadata"]["name"]
    }
