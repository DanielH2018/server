"""The instance-manager policy patch is upstream's ingress rules with the nodes named on iSCSI.

The patch replaces `ingress` whole, so without this a Longhorn release that adds a rule would
lose it.
"""

import copy

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

from _k8s_render import host_context

FILES = K8S_ROLES / "longhorn" / "files"
PATCH = FILES / "patches" / "longhorn-instance-manager-policy.yaml"
ISCSI = [{"protocol": "TCP", "port": 3260}]


def _patched() -> list[dict]:
    patch: dict = as_object(yaml_fast.safe_load(PATCH.read_text()), PATCH.name)
    return patch["spec"]["ingress"]


def _upstream() -> list[dict]:
    text = (FILES / "upstream" / "longhorn.yaml").read_text()
    docs: list[dict] = [d for d in yaml_fast.safe_load_all(text) if isinstance(d, dict)]
    (policy,) = [
        d
        for d in docs
        if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "instance-manager"
    ]
    return policy["spec"]["ingress"]


def _with_nodes(ingress: list[dict]) -> list[dict]:
    rules = copy.deepcopy(ingress)
    (iscsi,) = [r for r in rules if r.get("ports") == ISCSI]
    assert "from" not in iscsi, "upstream names the callers itself: drop the patch"
    iscsi["from"] = [
        {"ipBlock": {"cidr": cidr}} for cidr in host_context()["k3s_cni0_gateways"]
    ]
    return rules


def test_the_patch_is_upstreams_rules_with_the_nodes_named():
    assert _patched() == _with_nodes(_upstream())


def test_a_rule_a_release_adds_is_flagged():
    grown = [*_upstream(), {"ports": [{"protocol": "TCP", "port": 1}]}]
    assert _patched() != _with_nodes(grown)
