"""longhorn-manager may detach a volume only from a node that cannot unmount it itself.

Each case is one VolumeAttachment delete, judged once per Node as the API server does for a
binding that selects every Node.
"""

import pytest
from _admission_cel import negated, verdicts
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

UPSTREAM = K8S_ROLES / "longhorn" / "files" / "upstream" / "longhorn.yaml"
POLICY = "longhorn-detach-after-unmount"
MANAGER = "system:serviceaccount:longhorn-system:longhorn-service-account"
OUT_OF_SERVICE = {
    "key": "node.kubernetes.io/out-of-service",
    "value": "nodeshutdown",
    "effect": "NoExecute",
}
UNREACHABLE = {"key": "node.kubernetes.io/unreachable", "effect": "NoExecute"}


def _objects() -> dict[str, dict]:
    text = render_role_template("longhorn", "detach-after-unmount.yaml")
    docs: list[dict] = [as_object(d, "policy") for d in yaml_fast.safe_load_all(text)]
    return {d["kind"]: d for d in docs}


@pytest.fixture(scope="module")
def policy() -> dict:
    return _objects()["ValidatingAdmissionPolicy"]


def _node(name: str, ready: str | None, *taints: dict) -> dict:
    node: dict = {"metadata": {"name": name}, "spec": {}, "status": {}}
    if taints:
        node["spec"]["taints"] = list(taints)
    if ready:
        node["status"]["conditions"] = [
            {"type": "MemoryPressure", "status": "False"},
            {"type": "Ready", "status": ready},
        ]
    return node


def _attachment(attacher: str = "driver.longhorn.io") -> dict:
    return {
        "metadata": {"name": "csi-1"},
        "spec": {"attacher": attacher, "nodeName": "old"},
    }


def _results(
    policy: dict, node: dict, attachment: dict, user: str = MANAGER
) -> list[bool]:
    request = {"operation": "DELETE", "userInfo": {"username": user}}
    return list(verdicts(policy, request, None, attachment, node).values())


@pytest.mark.parametrize("taints", [(), (UNREACHABLE,)], ids=["no-taint", "other"])
def test_a_ready_node_keeps_its_attachment(policy: dict, taints: tuple[dict, ...]):
    node = _node("old", "True", *taints)
    assert _results(policy, node, _attachment()) == [False]


@pytest.mark.parametrize(
    "node",
    [
        _node("old", "Unknown", UNREACHABLE),
        _node("old", "False"),
        _node("old", None),
        _node("old", "True", OUT_OF_SERVICE),
        _node("new", "True"),
    ],
    ids=["unreachable", "not-ready", "no-status", "out-of-service", "another-node"],
)
def test_a_node_that_cannot_unmount_is_detached(policy: dict, node: dict):
    assert _results(policy, node, _attachment()) == [True]
    assert _results(negated(policy), node, _attachment()) == [False]


def test_every_other_account_and_driver_passes_unjudged(policy: dict):
    node = _node("old", "True")
    kubernetes = "system:serviceaccount:kube-system:attachdetach-controller"
    assert _results(policy, node, _attachment(), kubernetes) == []
    assert _results(policy, node, _attachment("other.csi.driver")) == []


def test_the_binding_judges_every_node_and_admits_a_deleted_one():
    objects = _objects()
    policy = objects["ValidatingAdmissionPolicy"]
    assert policy["metadata"]["name"] == POLICY
    assert policy["spec"]["paramKind"] == {"apiVersion": "v1", "kind": "Node"}
    assert objects["ValidatingAdmissionPolicyBinding"]["spec"] == {
        "policyName": POLICY,
        "validationActions": ["Deny"],
        "paramRef": {"selector": {}, "parameterNotFoundAction": "Allow"},
    }


def test_the_policy_names_the_account_the_pod_controller_runs_as():
    upstream: list[dict] = [
        d for d in yaml_fast.safe_load_all(UPSTREAM.read_text()) if isinstance(d, dict)
    ]
    (global_manager,) = [
        d
        for d in upstream
        if d["kind"] == "Deployment"
        and d["metadata"]["name"] == "longhorn-global-manager"
    ]
    account = global_manager["spec"]["template"]["spec"]["serviceAccountName"]
    namespace = global_manager["metadata"]["namespace"]
    assert MANAGER == f"system:serviceaccount:{namespace}:{account}"
